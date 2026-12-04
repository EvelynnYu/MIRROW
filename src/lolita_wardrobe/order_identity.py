"""Keep stable order matches separate from wearable card details."""
from hashlib import sha256
import re
import unicodedata

from .taobao_public import product_from_url

_SOURCE_LINE = re.compile(r"^\s*(店铺|商品来源|购买规格|商品规格|来源记录)\s*[:：]\s*(.*)$")
_SIZE = r"(?:均码|[大小中]码|[23]?X{0,3}[SML]|F|\d{1,2})"


def spec_key(value):
    return re.sub(r"[\s·;；]+", "", unicodedata.normalize("NFKC", value).casefold())


def order_keys(product_id, spec):
    product = sha256(product_id.encode()).hexdigest()[:24]
    sku = sha256((product_id + "|" + spec_key(spec)).encode()).hexdigest()[:24]
    return product, sku


def separate_purchase(description):
    notes, fields = [], {}
    for line in (description or "").splitlines():
        match = _SOURCE_LINE.fullmatch(line)
        if match:
            fields[match[1]] = match[2]
        else:
            notes.append(line)
    spec = fields.get("购买规格") or fields.get("商品规格") or ""
    try:
        product = product_from_url(fields["商品来源"]) if fields.get("商品来源") else None
    except ValueError:
        product = None
    keys = order_keys(product["item_id"], spec) if product else (None, None)
    return ("\n".join(notes).strip() if fields else (description or "")), spec, keys


def visual_variant(spec):
    # Keep the purchased colour, cut and hem length. Quantity, size and separately bought pieces are administrative.
    text = re.split(r"[；;，,]\s*另购", spec, maxsplit=1)[0]
    text = re.sub(r"(?<![a-zA-Z\d])(?:尺码\s*)?" + _SIZE + r"(?![a-zA-Z\d.]|\s*(?:cm|mm|厘米|毫米|公分|裙长|码数))", " ", text, flags=re.I)
    return " · ".join(" ".join(part.split()) for part in re.split(r"[·;；]", text) if part.strip())[:100]


def photo_source(source):
    return source if source in {"人台", "人台图", "平铺", "平铺图", "挂拍", "挂拍图", "真人", "真人图"} else None


def styling_note(note):
    # Earlier Weidian imports prefixed the editable note with their separate size field.
    return re.sub(r"^尺码\s+" + _SIZE + r"(?:\s*·\s*|$)", "", note or "", count=1, flags=re.I).strip()


async def migrate_purchase_fields(db):
    rows = await (await db.execute(
        "SELECT id,description,variant_label,package_source,package_note FROM items"
    )).fetchall()
    for iid, old, variant, source, note in rows:
        description, spec, (product, sku) = separate_purchase(old)
        style = visual_variant(spec) if spec and (not variant or variant == spec[:100]) else variant
        if source or product or description != (old or "") or style != variant or styling_note(note) != (note or ""):
            await db.execute("""
                UPDATE items SET description=?,variant_label=?,package_source=?,package_note=?,
                order_product_key=?,order_sku_key=? WHERE id=?
            """, (description or None, style or None, photo_source(source), styling_note(note) or None, product, sku, iid))
