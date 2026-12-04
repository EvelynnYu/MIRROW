"""SQLite database for wardrobe items and weather cache."""

import json
import asyncio
import aiosqlite
from pathlib import Path
from .group_order import ordered_members
import os
from datetime import datetime, timezone
from uuid import UUID, uuid5
from zoneinfo import ZoneInfo


def implicit_group_id(namespace, kind, name):
    return uuid5(UUID(namespace), kind + ':' + name).hex

_TIMEZONE = os.getenv("TIMEZONE", "Asia/Shanghai")


# ── Category enums ──────────────────────────────────────────────

CLOTHING_CATEGORIES = [
    "衬裙", "裙撑", "打底裙", "衬衫", "内搭", "外搭", "外套",
    "JSK", "OP", "SK", "腰封", "胸衣", "围裙", "罩裙", "袜子", "鞋",
    "假发", "头饰", "耳饰", "颈饰", "手饰", "包",
]

# Categories that participate in outfit scoring
SCORING_CATEGORIES = {"衬裙", "裙撑", "打底裙", "衬衫", "内搭", "外搭", "外套", "JSK", "OP", "SK", "腰封", "胸衣", "围裙", "罩裙"}
ACCESSORY_CATEGORIES = {"假发", "袜子", "鞋", "头饰", "耳饰", "颈饰", "手饰", "包"}

CATEGORY_DESCRIPTIONS = {
    "衬裙": "旧版兼容分类；用 foundation_role 区分裙撑或打底裙",
    "裙撑": "穿在主体裙装内部提供廓形和蓬度的 petticoat",
    "打底裙": "穿在主体裙装内部用于防透或增加舒适度，不承担主要撑形",
    "衬衫": "可单穿的内搭上衣，可与 JSK/SK 搭配",
    "内搭": "不可单穿的贴身层（透明/过短/抹胸），需搭配 JSK/OP 覆盖上半身",
    "外搭": "穿在 JSK/OP 外的轻薄罩衫/开衫",
    "外套": "外出时的外层保暖衣物（大衣/斗篷等）",
    "JSK": "无袖连衣裙，jumper skirt，需内搭衬衫或内搭",
    "OP": "有袖连衣裙，one piece，可单穿或加外套",
    "SK": "半裙，skirt，需搭配衬衫或内搭+外搭",
    "腰封": "腰部装饰或束腰层，通常不覆盖胸部；不代替上衣或主体裙装",
    "胸衣": "贴合胸腰的紧身上衣，单穿或内穿衬衫／内搭、配 SK；不作为 JSK／OP 外罩层，区别于腰封",
    "围裙": "覆盖前身或裙面的围裙层；不自动代替主体裙装或上衣",
    "罩裙": "穿在主体裙装外改变裙面、层次和轮廓的 overskirt；区别于内穿裙撑和独立 SK",
    "袜子": "及膝袜/连裤袜/短袜等",
    "鞋": "lo鞋/制服鞋/高跟鞋等",
    "假发": "用于造型的整顶假发；观察发色、刘海、长度、卷直与体量，不包含同图头饰或真人面容",
    "头饰": "发夹/发带/KC/BNT/发箍等",
    "耳饰": "耳环/耳夹等",
    "颈饰": "项链/choker/领饰等",
    "手饰": "手链/手套/腕饰/戒指等",
    "包": "手提包/斜挎包等随身配件",
}

# ── Label enums ─────────────────────────────────────────────────

COLORS_10 = ["红", "橙", "黄", "绿", "蓝", "紫", "粉", "棕", "黑", "白"]
ACHROMATIC = {"黑", "白", "灰"}
STYLE_TAGS = ["哥特", "优雅", "甜美", "华丽", "elo"]

SLEEVE_LENGTH = {
    "外搭": ["短袖", "长袖"],
    "外套": ["短袖", "长袖"],
    "OP": ["短袖", "中袖", "长袖"],
    "衬衫": ["短袖", "中袖", "长袖"],
}

SLEEVE_STYLE = {
    "外搭": ["窄袖", "常规袖", "宽袖"],
    "外套": ["窄袖", "常规袖", "宽袖"],
    "内搭": ["窄型袖", "小姬袖", "大姬袖", "泡泡袖", "飞袖", "mini袖"],
    "衬衫": ["窄型袖", "小姬袖", "大姬袖", "泡泡袖", "飞袖", "mini袖"],
    "OP": ["窄型袖", "小姬袖", "大姬袖", "泡泡袖", "飞袖", "mini袖"],
}

# Sleeve styles that prevent wearing 外搭 (too voluminous)
PUFFY_SLEEVE_STYLES = {"泡泡袖"}

SKIRT_LENGTH = ["短裙", "中裙", "长裙"]
THICKNESS = ["薄", "中", "厚"]
FABRIC_TYPE = ["纯色", "柄图"]
VISUAL_WEIGHT = ["高", "中", "低"]
HEEL_HEIGHT = ["平底", "低跟", "中跟", "高跟"]
TOE_SHAPE = ["尖头", "圆头", "方头"]
ACCESSORY_TYPE = ["头饰", "耳饰", "颈饰", "手饰"]

TEMPERATURE_SCORE_RANGE = (1, 10)


def now_iso() -> str:
    return datetime.now(ZoneInfo(_TIMEZONE)).strftime("%Y-%m-%dT%H:%M:%S")


# ── Schema ──────────────────────────────────────────────────────

CURRENT_SCHEMA_VERSION = 6

JSON_FIELDS = frozenset({
    "pattern_colors", "style_tags", "wear_preferences", "style_profile",
    "motifs", "material_language", "field_evidence",
})
BOOLEAN_FIELDS = frozenset({
    "is_transparent_or_crop", "blouseless_ok", "covers_torso", "name_from_set",
})
ITEM_WRITE_FIELDS = (
    "name", "description", "category", "image_path", "package_source", "package_color", "package_note",
    "primary_color", "secondary_color", "pattern_colors",
    "style_tags", "temperature_score", "sleeve_length", "sleeve_style",
    "visual_weight", "is_transparent_or_crop", "skirt_length", "thickness",
    "saturation", "fabric_type", "pattern_element", "pattern_atmosphere",
    "heel_height", "toe_shape", "shoe_element", "accessory_type", "set_name",
    "wear_preferences", "style_profile", "motifs", "decor_density",
    "material_language", "foundation_role", "intended_petticoat_shape",
    "petticoat_shape", "skirt_capacity", "petticoat_volume",
    "petticoat_visibility", "blouseless_ok", "covers_torso", "visual_volume",
    "field_evidence", "series_name", "variant_label", "name_from_set",
)

# Columns are repeated in the migration map deliberately: CREATE TABLE handles a
# fresh install, while the map upgrades the early test database in place.
MIGRATION_COLUMNS = {
    "order_product_key": "TEXT",
    "order_sku_key": "TEXT",
    "package_id": "TEXT",
    "package_source": "TEXT",
    "package_color": "TEXT",
    "package_note": "TEXT",
    "series_name": "TEXT",
    "variant_label": "TEXT",
    "name_from_set": "INTEGER",
    "saturation": "TEXT",
    "set_name": "TEXT",
    "style_profile": "TEXT",
    "motifs": "TEXT",
    "decor_density": "TEXT",
    "material_language": "TEXT",
    "foundation_role": "TEXT",
    "intended_petticoat_shape": "TEXT",
    "petticoat_shape": "TEXT",
    "skirt_capacity": "TEXT",
    "petticoat_volume": "TEXT",
    "petticoat_visibility": "TEXT",
    "blouseless_ok": "INTEGER",
    "covers_torso": "INTEGER",
    "visual_volume": "TEXT",
    "field_evidence": "TEXT",
}


SCHEMA = """
CREATE TABLE IF NOT EXISTS items (
    id TEXT PRIMARY KEY,
    name TEXT,
    description TEXT,
    category TEXT NOT NULL,
    image_path TEXT,

    -- Colors
    primary_color TEXT,
    secondary_color TEXT,
    pattern_colors TEXT,          -- JSON array of colors extracted from print

    -- Style
    style_tags TEXT,              -- JSON array
    temperature_score INTEGER,

    -- Outerwear / Coat specific
    sleeve_length TEXT,           -- 短袖/长袖 (外搭/外套), 短袖/中袖/长袖 (OP/衬衫)
    sleeve_style TEXT,            -- 窄袖/常规袖/宽袖 (外搭/外套), 窄型袖/小姬袖/大姬袖 (内搭/衬衫/OP)

    -- Innerwear / Shirt / OP specific
    visual_weight TEXT,           -- 高/中/低
    is_transparent_or_crop INTEGER DEFAULT 0,  -- 0/1, 内搭专用

    -- JSK / SK specific
    skirt_length TEXT,            -- 短裙/中裙/长裙

    -- Common clothing
    thickness TEXT,               -- 薄/中/厚
    saturation TEXT,              -- 高/中/低 — color saturation level
    fabric_type TEXT,             -- 纯色/柄图
    pattern_element TEXT,         -- 柄图元素（草莓/松鼠等）
    pattern_atmosphere TEXT,      -- 柄图氛围（甜系/暗黑/清新/复古/华丽等）

    -- Shoes specific
    heel_height TEXT,
    toe_shape TEXT,
    shoe_element TEXT,

    -- Accessory specific
    accessory_type TEXT,          -- 头饰/耳饰/颈饰/手饰

    -- Set / Series
    set_name TEXT,                -- 套装名，同套单品天然加分

    -- Preferences
    wear_preferences TEXT,        -- JSON object

    -- Evidence-aware Lolita scoring v2
    style_profile TEXT,           -- JSON object: family/theme/era/palette axes
    motifs TEXT,                  -- JSON array of observed decorative motifs
    decor_density TEXT,           -- minimal/light/medium/rich/ornate
    material_language TEXT,       -- JSON array of visible material/finish cues
    foundation_role TEXT,         -- petticoat/underskirt (legacy 衬裙 disambiguation)
    intended_petticoat_shape TEXT,-- bell/A-line/cupcake/unknown
    petticoat_shape TEXT,         -- bell/A-line/cupcake/unknown
    skirt_capacity TEXT,          -- none/low/medium/high/extra
    petticoat_volume TEXT,        -- none/low/medium/high/extra
    petticoat_visibility TEXT,    -- hidden/intentional/exposed/unknown
    blouseless_ok INTEGER,        -- nullable evidence, not false by default
    covers_torso INTEGER,         -- nullable evidence, not false by default
    visual_volume TEXT,           -- low/medium/high/extra
    field_evidence TEXT,          -- JSON object keyed by field

    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS wardrobe_missing_members (
    group_id TEXT NOT NULL,
    item_share_id TEXT NOT NULL,
    PRIMARY KEY(group_id, item_share_id)
);

CREATE TABLE IF NOT EXISTS weather_cache (
    city TEXT PRIMARY KEY,
    weather_data TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS schema_meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_items_category ON items(category);
CREATE INDEX IF NOT EXISTS idx_items_created ON items(created_at);

-- Display groups never substitute for a wearable item or its reference image.
CREATE TABLE IF NOT EXISTS wardrobe_groups (
    id TEXT PRIMARY KEY,
    kind TEXT NOT NULL CHECK(kind IN ('series','set')),
    name TEXT NOT NULL,
    image_path TEXT,
    lead_item_id TEXT,
    member_order TEXT,
    updated_at TEXT NOT NULL,
    UNIQUE(kind, name)
);
"""


class WardrobeDB:
    def __init__(self, db_path: str):
        self.db_path = db_path
        self._conn: aiosqlite.Connection | None = None
        self._lock = asyncio.Lock()
        self._init_lock = asyncio.Lock()

    async def init(self):
        if self._conn is not None:
            return
        async with self._init_lock:
            if self._conn is not None:
                return
            Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
            async with aiosqlite.connect(self.db_path) as db:
                await db.executescript(SCHEMA)
                await db.execute("BEGIN IMMEDIATE")
                await self._run_migrations(db)
                await db.commit()
            self._conn = await aiosqlite.connect(self.db_path)
            self._conn.row_factory = aiosqlite.Row

    async def _run_migrations(self, db: aiosqlite.Connection) -> None:
        """Upgrade all known legacy wardrobe schemas; safe to run repeatedly."""
        cursor = await db.execute("PRAGMA table_info(items)")
        existing = {row[1] for row in await cursor.fetchall()}
        for column, declaration in MIGRATION_COLUMNS.items():
            if column not in existing:
                await db.execute(f'ALTER TABLE items ADD COLUMN "{column}" {declaration}')
        if "order_product_key" not in existing and "description" in existing:
            from .order_identity import migrate_purchase_fields
            await migrate_purchase_fields(db)
        group_columns = await (await db.execute("PRAGMA table_info(wardrobe_groups)")).fetchall()
        if 'lead_item_id' not in {column[1] for column in group_columns}:
            await db.execute("ALTER TABLE wardrobe_groups ADD COLUMN lead_item_id TEXT")
        if 'member_order' not in {column[1] for column in group_columns}:
            await db.execute("ALTER TABLE wardrobe_groups ADD COLUMN member_order TEXT")
        await db.execute("CREATE UNIQUE INDEX IF NOT EXISTS wardrobe_public_items ON items(coalesce(package_id,id))")
        await db.execute("INSERT OR IGNORE INTO schema_meta(key,value) VALUES ('group_namespace',lower(hex(randomblob(16))))")
        await db.execute(
            "INSERT OR REPLACE INTO schema_meta (key, value) VALUES (?, ?)",
            ("schema_version", str(CURRENT_SCHEMA_VERSION)),
        )

    async def close(self):
        """Close the persistent database connection. Call on shutdown."""
        if self._conn is not None:
            await self._conn.close()
            self._conn = None

    async def _execute(self, sql: str, params=None):
        """Execute SQL with the persistent connection, under lock."""
        if self._conn is None:
            await self.init()
        async with self._lock:
            if params is not None:
                cursor = await self._conn.execute(sql, params)
            else:
                cursor = await self._conn.execute(sql)
            await self._conn.commit()
            return cursor

    async def _fetchone(self, sql: str, params=None):
        cursor = await self._execute(sql, params)
        return await cursor.fetchone()

    async def _fetchall(self, sql: str, params=None):
        cursor = await self._execute(sql, params)
        return await cursor.fetchall()

    # ── Item CRUD ───────────────────────────────────────────────

    async def add_item(self, data: dict) -> dict:
        import uuid
        item_id = uuid.uuid4().hex[:12]
        now = now_iso()

        data = dict(data)
        data.pop('name_from_set',None)  # derived internally, not an editable property
        for field in ('set_name','series_name','variant_label'):
            if isinstance(data.get(field),str):data[field]=data[field].strip() or None
        if not str(data.get('name') or '').strip() and data.get('set_name'):
            data.update(name=data['set_name'], name_from_set=True)
        errors = validate_item_data(data)
        if errors:
            raise ValueError("; ".join(errors))
        columns = ("id",) + ITEM_WRITE_FIELDS + ("created_at", "updated_at")
        values = (item_id,) + tuple(
            self._encode_field(field, data.get(field)) for field in ITEM_WRITE_FIELDS
        ) + (now, now)
        placeholders = ",".join("?" for _ in columns)
        await self._execute(
            f"INSERT INTO items ({','.join(columns)}) VALUES ({placeholders})",
            values,
        )

        return await self.get_item(item_id)

    async def imported_items(self, card_ids: list[str]) -> list[dict]:
        """Read existing cards for a retryable image-import submission."""
        if not card_ids:
            return []
        await self.init()
        placeholders = ",".join("?" for _ in card_ids)
        async with self._lock:
            cursor = await self._conn.execute(
                f"SELECT * FROM items WHERE id IN ({placeholders})", card_ids
            )
            rows = await cursor.fetchall()
        by_key = {row["id"]: self._row_to_dict(row) for row in rows}
        return [by_key[key] for key in card_ids if key in by_key]

    async def add_imported_items(self, entries: list[tuple[str, dict]]) -> tuple[list[dict], bool]:
        """Create an explicitly confirmed image-import batch in one SQLite transaction."""
        rows, inserted = await self.import_card_members(entries)
        return rows, bool(inserted)

    async def import_card_members(self, entries: list[tuple[str, dict]], *, set_name: str = "",
                                  expected_existing: frozenset[str] = frozenset()) -> tuple[list[dict], set[str]]:
        """Insert a source's missing pieces and link its existing members atomically."""
        await self.init()
        keys = [key for key, _ in entries]
        if len(keys) != len(set(keys)):
            raise ValueError("批量导入卡片有重复标识")
        prepared = []
        for card_id, value in entries:
            data = dict(value)
            data.pop("name_from_set", None)
            for field in ("set_name", "series_name", "variant_label"):
                if isinstance(data.get(field), str):
                    data[field] = data[field].strip() or None
            if set_name:
                data["set_name"] = set_name
                if not str(data.get("name") or "").strip():
                    data.update(name=set_name, name_from_set=True)
            errors = validate_item_data(data)
            if errors:
                raise ValueError("; ".join(errors))
            prepared.append((card_id, data, now_iso()))
        async with self._lock:
            placeholders = ",".join("?" for _ in keys)
            try:
                await self._conn.execute("BEGIN IMMEDIATE")
                cursor = await self._conn.execute(
                    f"SELECT * FROM items WHERE id IN ({placeholders})", keys
                )
                existing_rows = await cursor.fetchall()
                existing = {row["id"]: self._row_to_dict(row) for row in existing_rows}
                if expected_existing - existing.keys():
                    raise ValueError("已有部件在导入期间被移除，请重新读取柜子")
                if set_name and any(key in existing and key not in expected_existing
                                    and existing[key]["category"] != data["category"] for key, data, _ in prepared):
                    raise ValueError("这个部件位置已导入其他款式，请重新读取柜子")
                inserted = set(keys) - existing.keys()
                if not inserted:
                    await self._conn.rollback()
                    return [existing[key] for key in keys], set()
                if existing and not set_name:
                    raise ValueError("这批导入有未完成记录，请刷新衣柜后确认")
                if set_name:
                    groups = {row["set_name"] for row in existing.values() if row.get("set_name")}
                    if groups and groups != {set_name}:
                        raise ValueError("已有部件所属套装已变化，请重新读取柜子")
                    if not groups and await (await self._conn.execute(
                            "SELECT 1 FROM items WHERE set_name=? LIMIT 1", (set_name,))).fetchone():
                        raise ValueError("衣柜已有同名套装，请修改套装名")
                    await self._conn.execute(
                        f"""UPDATE items SET set_name=?,updated_at=?,
                            name_from_set=CASE WHEN trim(coalesce(name,''))='' THEN 1 ELSE name_from_set END,
                            name=CASE WHEN trim(coalesce(name,''))='' THEN ? ELSE name END
                            WHERE id IN ({placeholders}) AND coalesce(set_name,'')=''""",
                        (set_name, now_iso(), set_name, *keys))
                columns = ("id",) + ITEM_WRITE_FIELDS + ("created_at", "updated_at")
                query = f"INSERT INTO items ({','.join(columns)}) VALUES ({','.join('?' for _ in columns)})"
                for item_id, data, now in prepared:
                    if item_id not in inserted:
                        continue
                    values = (item_id,) + tuple(
                        self._encode_field(field, data.get(field)) for field in ITEM_WRITE_FIELDS
                    ) + (now, now)
                    await self._conn.execute(query, values)
                await self._conn.commit()
            except BaseException:
                await self._conn.rollback()
                raise
            cursor = await self._conn.execute(
                f"SELECT * FROM items WHERE id IN ({placeholders})", keys
            )
            rows = await cursor.fetchall()
        by_key = {row["id"]: self._row_to_dict(row) for row in rows}
        return [by_key[key] for key in keys], inserted

    async def get_item(self, item_id: str) -> dict | None:
        row = await self._fetchone("SELECT * FROM items WHERE id = ?", (item_id,))
        return self._row_to_dict(row) if row else None

    async def get_items(self, item_ids: list[str]) -> list[dict]:
        """Fetch selected items in caller order with one database query."""
        if not item_ids:
            return []
        unique_ids = list(dict.fromkeys(item_ids))
        placeholders = ",".join("?" for _ in unique_ids)
        rows = await self._fetchall(
            f"SELECT * FROM items WHERE id IN ({placeholders})", unique_ids
        )
        by_id = {row["id"]: self._row_to_dict(row) for row in rows}
        return [by_id[item_id] for item_id in item_ids if item_id in by_id]

    async def list_items(self, category: str = "", sort_by: str = "created_at", limit: int = 100, offset: int = 0) -> list[dict]:
        query = "SELECT * FROM items"
        params = []
        if category:
            query += " WHERE category = ?"
            params.append(category)
        order = {"created_at": "created_at DESC", "updated_at": "updated_at DESC", "name": "name ASC"}.get(sort_by, "created_at DESC")
        query += f" ORDER BY {order}, id LIMIT ? OFFSET ?"
        params.extend([limit, offset])

        rows = await self._fetchall(query, params)
        return [self._row_to_dict(r) for r in rows]

    async def update_item(self, item_id: str, data: dict) -> dict | None:
        existing = await self.get_item(item_id)
        if not existing:
            return None

        changes = {key: value for key, value in data.items() if key in ITEM_WRITE_FIELDS and key!='name_from_set'}
        for field in ('set_name','series_name','variant_label'):
            if isinstance(changes.get(field),str):changes[field]=changes[field].strip() or None
        set_name = changes.get('set_name', existing.get('set_name'))
        if 'name' in changes:
            if not str(changes['name'] or '').strip() and set_name:
                changes.update(name=set_name, name_from_set=True)
            elif changes['name'] == existing.get('name') and existing.get('name_from_set'):
                changes.update(name=set_name or None,name_from_set=bool(set_name))
            else:
                changes['name_from_set'] = False
        elif 'set_name' in changes and (existing.get('name_from_set') or not existing.get('name')):
            changes.update(name=set_name or None, name_from_set=bool(set_name))
        if not changes:
            return existing
        validation_view = {**existing, **changes}
        errors = validate_item_data(validation_view, is_update=True)
        if errors:
            raise ValueError("; ".join(errors))
        assignments = [f'"{field}" = ?' for field in changes]
        values = [self._encode_field(field, value) for field, value in changes.items()]
        assignments.append("updated_at = ?")
        values.extend([now_iso(), item_id])
        await self._execute(
            f"UPDATE items SET {', '.join(assignments)} WHERE id = ?", values
        )

        return await self.get_item(item_id)

    async def delete_item(self, item_id: str) -> bool:
        from .card_library import remove_items
        await self.init()
        result = await asyncio.to_thread(remove_items, self.db_path, [item_id], missing_ok=True)
        return bool(result["deleted"])

    async def list_groups(self) -> list[dict]:
        """Group identity and membership are independent of member photos."""
        items = await self._fetchall(
            "SELECT id, coalesce(package_id,id) share_id, category,set_name,series_name "
            "FROM items ORDER BY created_at,rowid")
        metadata = {(r['kind'], r['name']): dict(r) for r in await self._fetchall(
            'SELECT id,kind,name,lead_item_id,member_order,updated_at FROM wardrobe_groups')}
        grouped = {}
        for item in items:
            for kind, field in [('set', 'set_name'), ('series', 'series_name')]:
                name = str(item[field] or '').strip()
                if name:
                    grouped.setdefault((kind, name), []).append(item)
        incomplete = {row[0] for row in await self._fetchall("SELECT DISTINCT group_id FROM wardrobe_missing_members")}
        groups = []
        for (kind, name), members in grouped.items():
            info = metadata.get((kind, name), {})
            preferred = json.loads(info.pop('member_order', None) or '[]')
            ordered = ordered_members(kind, members, preferred)
            group = {**info, 'kind':kind, 'name':name, 'manual_order':bool(preferred),
                     'member_ids':[item['id'] for item in ordered]}
            if group.get('id') in incomplete:
                group['incomplete'] = True
            groups.append(group)
        return groups

    async def merge_into_series(self, item_id: str, target_id: str, new_name: str = '') -> str:
        """Move one variant into the destination card, retaining its members and cover."""
        if item_id == target_id:
            raise ValueError('请选择另一张卡片')
        await self.init()
        async with self._lock:
            db = self._conn
            try:
                await db.execute('BEGIN IMMEDIATE')
                rows = await (await db.execute(
                    'SELECT id,name,series_name FROM items WHERE id IN (?,?)', (item_id,target_id))).fetchall()
                if len(rows) != 2:
                    raise ValueError('单品已变化，请刷新衣柜')
                target = next(row for row in rows if row['id'] == target_id)
                name = (target['series_name'] or new_name.strip() or target['name'] or '').strip()
                if not name or len(name) > 100:
                    raise ValueError('请填写系列名称，最多 100 字')
                if not target['series_name'] and await (await db.execute(
                        'SELECT 1 FROM items WHERE series_name=? AND id<>? LIMIT 1', (name,item_id))).fetchone():
                    raise ValueError('已有同名系列，请选择该系列或修改系列名称')
                stamp = now_iso()
                namespace = await (await db.execute("SELECT value FROM schema_meta WHERE key='group_namespace'")).fetchone()
                await db.execute('''INSERT INTO wardrobe_groups(id,kind,name,lead_item_id,updated_at)
                    VALUES(?,'series',?,?,?) ON CONFLICT(kind,name) DO UPDATE SET updated_at=excluded.updated_at,
                    lead_item_id=CASE WHEN wardrobe_groups.lead_item_id IN (SELECT id FROM items WHERE series_name=?)
                    THEN wardrobe_groups.lead_item_id ELSE excluded.lead_item_id END''',
                    (implicit_group_id(namespace[0], 'series', name),name,target_id,stamp,name))
                await db.execute('UPDATE items SET series_name=?,updated_at=? WHERE id IN (?,?)',
                                 (name,stamp,item_id,target_id))
                await db.commit()
            except BaseException:
                await db.rollback()
                raise
        return name

    async def save_group(self, *, kind: str, name: str, member_ids: list[str],
                         image_path: str | None = None, previous_name: str | None = None,
                         manual_order: bool | None = None, expected_members: list[str] | None = None) -> dict:
        """Update group membership and inherited names together."""
        name = name.strip()
        if kind not in {'series','set'} or not name or len(name)>100 or (not member_ids and not previous_name) or len(member_ids)>200 or len(set(member_ids))!=len(member_ids):
            raise ValueError('请填写分组名并选择不重复的单品（最多 200 件）')
        field = 'set_name' if kind == 'set' else 'series_name'
        await self.init()
        async with self._lock:
            db = self._conn
            try:
                await db.execute('BEGIN IMMEDIATE')
                placeholders = ','.join('?' for _ in member_ids)
                rows = await (await db.execute(f'SELECT id,coalesce(package_id,id) share_id,category FROM items WHERE id IN ({placeholders}) ORDER BY created_at,rowid', member_ids)).fetchall()
                if len(rows)!=len(member_ids):
                    raise ValueError('有成员已删除，请刷新后重选')
                old_name = (previous_name or name).strip()
                old_members = await (await db.execute(f"SELECT id FROM items WHERE {field}=?", (old_name,))).fetchall()
                old = await (await db.execute('SELECT * FROM wardrobe_groups WHERE kind=? AND name=?',(kind,old_name))).fetchone()
                conflict = await (await db.execute('SELECT id FROM wardrobe_groups WHERE kind=? AND name=?',(kind,name))).fetchone()
                if expected_members is not None and set(expected_members) != {r[0] for r in old_members}:
                    raise ValueError('分组已存在或成员已变化，请重新选择')
                if previous_name and not old_members and not old:
                    raise ValueError('该分组已移除，请刷新衣柜')
                if old_name != name and conflict:
                    raise ValueError('该分组名已存在，请在已有条目中整理成员')
                if old_name!=name and await (await db.execute(f'SELECT id FROM items WHERE {field}=? LIMIT 1',(name,))).fetchone():
                    raise ValueError('该分组名已有成员，请在已有条目中整理')
                stamp = now_iso()
                await db.execute(f'UPDATE items SET {field}=NULL,updated_at=? WHERE {field}=?',(stamp,old_name))
                await db.execute(f'UPDATE items SET {field}=?,updated_at=? WHERE id IN ({placeholders})',[name,stamp,*member_ids])
                if kind == 'set':
                    await db.execute(f'UPDATE items SET name=?,name_from_set=1 WHERE id IN ({placeholders}) AND (name IS NULL OR trim(name)=\'\' OR name_from_set=1)',[name,*member_ids])
                    # Removed inherited names should not retain a stale association.
                    await db.execute('UPDATE items SET name=NULL,name_from_set=0 WHERE set_name IS NULL AND name_from_set=1')
                namespace = await (await db.execute("SELECT value FROM schema_meta WHERE key='group_namespace'")).fetchone()
                group_id = old['id'] if old else implicit_group_id(namespace[0], kind, old_name)
                # The operator explicitly supplied the complete, new membership.
                # Renaming a partially imported set cannot make its missing garments reappear.
                if {row[0] for row in old_members} != set(member_ids):
                    await db.execute("DELETE FROM wardrobe_missing_members WHERE group_id=?", (group_id,))
                order = old['member_order'] if old else None
                if manual_order is not None and kind == 'set':
                    share_ids = {r['id']:r['share_id'] for r in rows}
                    order = json.dumps([share_ids[i] for i in member_ids]) if manual_order else None
                if member_ids:
                    await db.execute("""INSERT INTO wardrobe_groups(id,kind,name,member_order,updated_at)
                        VALUES(?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET name=excluded.name,
                        member_order=excluded.member_order,updated_at=excluded.updated_at""",(group_id,kind,name,order,stamp))
                else:
                    await db.execute("DELETE FROM wardrobe_groups WHERE id=?", (group_id,))
                await db.commit()
            except BaseException:
                await db.rollback()
                raise
        return {'id':group_id,'kind':kind,'name':name,'image_path':None,'member_ids':[r['id'] for r in ordered_members(kind, rows, json.loads(order or '[]'))],
                'manual_order':bool(order),'updated_at':stamp}

    async def search_items(self, query: str = "", color: str = "", style: str = "", category: str = "", limit: int = 50) -> list[dict]:
        conditions = []
        params = []

        if query:
            conditions.append("(name LIKE ? OR description LIKE ? OR pattern_element LIKE ?)")
            like = f"%{query}%"
            params.extend([like, like, like])
        if color:
            conditions.append("(primary_color = ? OR secondary_color = ?)")
            params.extend([color, color])
        if style:
            conditions.append("style_tags LIKE ?")
            params.append(f"%{style}%")
        if category:
            conditions.append("category = ?")
            params.append(category)

        where = " AND ".join(conditions) if conditions else "1=1"
        sql = f"SELECT * FROM items WHERE {where} ORDER BY created_at DESC LIMIT ?"
        params.append(limit)

        rows = await self._fetchall(sql, params)
        return [self._row_to_dict(r) for r in rows]

    async def get_stats(self) -> dict:
        rows = await self._fetchall("SELECT category, COUNT(*) as cnt FROM items GROUP BY category")
        stats = {cat: 0 for cat in CLOTHING_CATEGORIES}
        for row in rows:
            stats[row["category"]] = row["cnt"]
        stats["total"] = sum(stats.values())
        return stats

    # ── Weather ─────────────────────────────────────────────────

    async def get_weather(self, city: str) -> dict | None:
        row = await self._fetchone("SELECT * FROM weather_cache WHERE city = ?", (city,))
        if not row:
            return None
        data = json.loads(row["weather_data"])
        data["_cached_at"] = row["updated_at"]
        return data

    async def set_weather(self, city: str, weather_data: dict) -> None:
        now = datetime.now(timezone.utc).isoformat()
        await self._execute(
            "INSERT OR REPLACE INTO weather_cache (city, weather_data, updated_at) VALUES (?,?,?)",
            (city, json.dumps(weather_data, ensure_ascii=False), now),
        )

    # ── Helpers ─────────────────────────────────────────────────

    def _row_to_dict(self, row: aiosqlite.Row) -> dict:
        d = dict(row)
        d.pop("order_product_key", None)
        d.pop("order_sku_key", None)
        # Parse JSON fields
        for field in JSON_FIELDS:
            if d.get(field) and isinstance(d[field], str):
                try:
                    d[field] = json.loads(d[field])
                except json.JSONDecodeError:
                    d[field] = {} if field in {"wear_preferences", "style_profile", "field_evidence"} else []
        for field in BOOLEAN_FIELDS:
            d[field] = None if d.get(field) is None else bool(d[field])
        return d

    @staticmethod
    def _encode_field(field: str, value):
        if field in JSON_FIELDS:
            return json.dumps(value, ensure_ascii=False) if value is not None else None
        if field in BOOLEAN_FIELDS:
            return None if value is None else int(bool(value))
        return value


# ── Validation helpers ──────────────────────────────────────────

def validate_item_data(data: dict, is_update: bool = False) -> list[str]:
    """Validate item data, returns list of error messages."""
    errors = []
    for field in ("package_source","package_color","package_note"):
        if data.get(field) is not None and not isinstance(data[field], str):
            errors.append(f"{field} must be text")
    for field in ('set_name', 'series_name', 'variant_label'):
        if data.get(field) is not None and (not isinstance(data[field],str) or len(data[field])>100):
            errors.append(f'{field} must be text within 100 characters')

    if not data.get("category"):
        if not is_update:
            errors.append("category is required")
    elif data["category"] not in CLOTHING_CATEGORIES:
        errors.append(f"Invalid category: {data['category']}")

    cat = data.get("category", "")

    if data.get("primary_color") and data["primary_color"] not in COLORS_10:
        errors.append(f"primary_color must be one of {COLORS_10}")
    if data.get("secondary_color") and data["secondary_color"] not in COLORS_10:
        errors.append(f"secondary_color must be one of {COLORS_10}")

    if data.get("style_tags"):
        for tag in (data["style_tags"] if isinstance(data["style_tags"], list) else []):
            if tag not in STYLE_TAGS:
                errors.append(f"Invalid style tag: {tag}")

    ts = data.get("temperature_score")
    if ts is not None:
        try:
            ts = int(ts)
            if ts < 1 or ts > 10:
                errors.append("temperature_score must be 1-10")
        except (ValueError, TypeError):
            errors.append("temperature_score must be an integer")

    if data.get("sleeve_length") and cat in SLEEVE_LENGTH:
        if data["sleeve_length"] not in SLEEVE_LENGTH[cat]:
            errors.append(f"sleeve_length must be one of {SLEEVE_LENGTH[cat]}")

    if data.get("sleeve_style") and cat in SLEEVE_STYLE:
        if data["sleeve_style"] not in SLEEVE_STYLE[cat]:
            errors.append(f"sleeve_style must be one of {SLEEVE_STYLE[cat]}")

    if data.get("skirt_length") and data["skirt_length"] not in SKIRT_LENGTH:
        errors.append(f"skirt_length must be one of {SKIRT_LENGTH}")
    if data.get("thickness") and data["thickness"] not in THICKNESS:
        errors.append(f"thickness must be one of {THICKNESS}")
    if data.get("fabric_type") and data["fabric_type"] not in FABRIC_TYPE:
        errors.append(f"fabric_type must be one of {FABRIC_TYPE}")
    if data.get("visual_weight") and data["visual_weight"] not in VISUAL_WEIGHT:
        errors.append(f"visual_weight must be one of {VISUAL_WEIGHT}")
    if data.get("saturation") and data["saturation"] not in VISUAL_WEIGHT:
        errors.append(f"saturation must be one of {VISUAL_WEIGHT}")
    if data.get("heel_height") and data["heel_height"] not in HEEL_HEIGHT:
        errors.append(f"heel_height must be one of {HEEL_HEIGHT}")
    if data.get("toe_shape") and data["toe_shape"] not in TOE_SHAPE:
        errors.append(f"toe_shape must be one of {TOE_SHAPE}")

    return errors
