"""Portable v1 clothing records: local paths, credentials and personal settings never travel."""

import base64
import binascii
import hashlib
import io
from pathlib import Path
from uuid import uuid4

from PIL import Image, UnidentifiedImageError

from .wardrobe_db import CLOTHING_CATEGORIES

FORMAT = "lolita-wardrobe"
IMAGE_TYPES = {
    "JPEG": ("jpg", "image/jpeg"),
    "PNG": ("png", "image/png"),
    "WEBP": ("webp", "image/webp"),
    "GIF": ("gif", "image/gif"),
}
MAX_BYTES = 10 * 1024 * 1024
MAX_PIXELS = 40_000_000
# Public garment attributes. Local comments, preferences and model/context provenance stay local.
DETAIL_FIELDS = (
    "description",
    "primary_color",
    "secondary_color",
    "variant_label",
    "temperature_score",
    "sleeve_length",
    "sleeve_style",
    "visual_weight",
    "is_transparent_or_crop",
    "skirt_length",
    "thickness",
    "saturation",
    "fabric_type",
    "pattern_element",
    "pattern_atmosphere",
    "heel_height",
    "toe_shape",
    "shoe_element",
    "accessory_type",
    "decor_density",
    "foundation_role",
    "intended_petticoat_shape",
    "petticoat_shape",
    "skirt_capacity",
    "petticoat_volume",
    "petticoat_visibility",
    "blouseless_ok",
    "covers_torso",
    "visual_volume",
    "style_tags",
    "pattern_colors",
    "motifs",
    "material_language",
)
TEXT_LISTS = {"style_tags", "pattern_colors", "motifs", "material_language"}
BOOLS = {"is_transparent_or_crop", "blouseless_ok", "covers_torso"}


def identifier(v):
    return (
        isinstance(v, str) and 0 < len(v) <= 200 and bool(v.strip()) and "\x00" not in v
    )


def check(condition, message):
    if not condition:
        raise ValueError(message)


def table(raw, key):
    entries = raw.get(key)
    check(isinstance(entries, list), f"服装卡缺少 {key} 列表")
    records = {}
    for row in entries:
        check(isinstance(row, dict) and identifier(row.get("id")), f"{key} 编号无效")
        check(row["id"] not in records, f"{key} 编号重复")
        records[row["id"]] = row
    return records


def image_data(data, claimed=None, *, legacy_bmp=False):
    check(0 < len(data) <= MAX_BYTES, "单张资料图须在 10 MB 以内")
    try:
        with Image.open(io.BytesIO(data)) as im:
            check(im.width * im.height <= MAX_PIXELS, "资料图像素超过上限")
            fmt = im.format
            if legacy_bmp and fmt == "BMP":
                out = io.BytesIO()
                im.save(out, format="PNG")
                return image_data(out.getvalue(), "image/png")
            check(fmt in IMAGE_TYPES, "资料图格式须为 JPEG、PNG、WebP 或 GIF")
            im.verify()
        with Image.open(io.BytesIO(data)) as decoded:
            decoded.load()
    except (
        OSError,
        ValueError,
        UnidentifiedImageError,
        Image.DecompressionBombError,
        SyntaxError,
    ) as exc:
        raise ValueError("资料图无效或不完整") from exc
    ext, mime = IMAGE_TYPES[fmt]
    check(claimed is None or mime == claimed, "资料图声明与实际格式不一致")
    return data, ext, mime


def details(record):
    raw = record.get("details", {})
    check(isinstance(raw, dict), "单品详情格式不正确")
    out = {k: raw[k] for k in DETAIL_FIELDS if k in raw and raw[k] is not None}
    for k, v in out.items():
        if k in TEXT_LISTS:
            ok = isinstance(v, list) and all(isinstance(item, str) for item in v)
        elif k in BOOLS:
            ok = type(v) is bool
        elif k == "temperature_score":
            ok = type(v) is int and 1 <= v <= 10
        else:
            ok = isinstance(v, str)
        check(ok, f"单品详情 {k} 格式不正确")
    return out


class CardDocument:
    def __init__(self, data):
        check(
            isinstance(data, dict) and data.get("format") == FORMAT,
            "请选择小衣柜导出的服装卡文件",
        )
        check(
            type(data.get("version")) is int and data["version"] == 1,
            "服装卡版本暂不支持",
        )
        self.items = table(data, "items")
        self.groups = table(data, "groups")
        images = table(data, "images")
        check(self.items, "服装卡内没有单品")
        self.media = {}
        for id_, image in images.items():
            encoded = image.get("base64")
            check(
                isinstance(encoded, str) and len(encoded) <= ((MAX_BYTES + 2) // 3) * 4,
                "单张资料图须在 10 MB 以内",
            )
            check(
                image.get("mime") in [v[1] for v in IMAGE_TYPES.values()],
                "资料图媒体类型不正确",
            )
            try:
                decoded = base64.b64decode(encoded, validate=True)
            except (ValueError, binascii.Error) as exc:
                raise ValueError("资料图编码无效") from exc
            self.media[id_] = image_data(decoded, image["mime"])

        groups_by_member = {}
        for g in self.groups.values():
            check(
                g.get("type") in ("set", "series")
                and isinstance(g.get("name"), str)
                and 0 < len(g["name"].strip()) <= 100,
                "分组名称或类型无效",
            )
            members = g.get("members")
            check(
                isinstance(members, list)
                and all(identifier(m) for m in members)
                and len(set(members)) == len(members),
                "分组成员无效或重复",
            )
            for member in members:
                groups_by_member.setdefault(member, set()).add(g["id"])

        for i in self.items.values():
            check(
                all(
                    isinstance(i.get(k), str)
                    for k in ("name", "category", "color", "source", "note")
                ),
                "单品文字资料不完整",
            )
            check(
                i["category"] in CLOTHING_CATEGORIES,
                f"衣柜不认识这个分类：{i['category']}",
            )
            check(identifier(i.get("photo")) and i["photo"] in images, "单品资料图缺失")
            check("group" in i, "单品缺少分组字段")
            memberships = self.memberships(i)
            check(
                all(identifier(gid) and gid in self.groups for gid in memberships),
                "单品引用的分组不存在",
            )
            check(
                len({self.groups[gid]["type"] for gid in memberships})
                == len(memberships),
                "同一单品只能属于一个套装和一个系列",
            )
            check(
                set(memberships) == groups_by_member.get(i["id"], set()),
                "分组与单品的关联不一致",
            )
            details(i)

    @staticmethod
    def memberships(item):
        secondary = item.get("also_in", [])
        check(isinstance(secondary, list) and len(secondary) <= 1, "分组关联格式无效")
        return ([item["group"]] if item["group"] is not None else []) + secondary


class CardPhotos:
    def __init__(self, directory, prefix="/static/wardrobe/"):
        self.directory = Path(directory).resolve()
        self.prefix = prefix

    def read(self, public_path):
        check(
            isinstance(public_path, str) and public_path.startswith(self.prefix),
            "这件衣物缺少可分享的本地资料图",
        )
        filename = public_path[len(self.prefix) :]
        target = (self.directory / filename).resolve()
        check(
            Path(filename).name == filename
            and target.parent == self.directory
            and target.is_file(),
            "衣物资料图不存在或路径无效",
        )
        check(target.stat().st_size <= MAX_BYTES, "资料图超过 10 MB")
        return image_data(target.read_bytes(), legacy_bmp=True)

    def save(self, media, created):
        data, ext, _mime = media
        digest = hashlib.sha256(data).hexdigest()
        target = self.directory / f"{digest}.{ext}"
        self.directory.mkdir(parents=True, exist_ok=True)
        check(target.resolve().parent == self.directory, "图片保存位置无效")
        if target.exists():
            check(
                hashlib.sha256(target.read_bytes()).hexdigest() == digest,
                "原有资料图内容不一致",
            )
        else:
            temp = self.directory / f".{uuid4().hex}.tmp"
            try:
                temp.write_bytes(data)
                temp.replace(target)
                created.append(target)
            finally:
                temp.unlink(missing_ok=True)
        return self.prefix + target.name
