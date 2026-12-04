"""Group management, garment attributes and local photo intake."""
import asyncio
import base64
import binascii

from pydantic import BaseModel, ConfigDict

from .card_format import MAX_BYTES, image_data


class ScoringDetails(BaseModel):
    """Optional garment observations used by the V2 rubric."""
    model_config = ConfigDict(extra="forbid")
    saturation: str | None = None
    style_profile: dict | None = None
    motifs: list[str] | None = None
    decor_density: str | None = None
    material_language: list[str] | None = None
    foundation_role: str | None = None
    intended_petticoat_shape: str | None = None
    petticoat_shape: str | None = None
    skirt_capacity: str | None = None
    petticoat_volume: str | None = None
    petticoat_visibility: str | None = None
    blouseless_ok: bool | None = None
    covers_torso: bool | None = None
    visual_volume: str | None = None
    field_evidence: dict | None = None


def register_inventory_tools(mcp, db, photos):
    @mcp.tool()
    async def wardrobe_store_photo(image_base64: str) -> str:
        """保存用户选定的 JPEG、PNG、WebP 或 GIF，返回可填写到 image_path 的衣柜图片标识。"""
        if len(image_base64) > 4 * ((MAX_BYTES + 2) // 3):
            raise ValueError("资料图超过 10 MB")
        def store():
            try:
                raw = base64.b64decode(image_base64, validate=True)
            except (ValueError, binascii.Error) as exc:
                raise ValueError("请传入单张图片的 base64 内容") from exc
            return photos.save(image_data(raw), [])
        return await asyncio.to_thread(store)

    @mcp.tool()
    async def wardrobe_groups() -> list[dict]:
        """列出本柜的套装与系列，包含成员和顺序。"""
        return await db.list_groups()

    @mcp.tool()
    async def wardrobe_save_group(kind: str, name: str, member_ids: list[str],
                                  previous_name: str | None = None, image_path: str | None = None,
                                  manual_order: bool | None = None, expected_members: list[str] | None = None) -> dict:
        """创建或编辑套装(set)或系列(series)。改名或解除原组时提供 previous_name，可用 expected_members 校验原成员。"""
        if image_path:
            await asyncio.to_thread(photos.read, image_path)
        return await db.save_group(kind=kind, name=name, member_ids=member_ids, previous_name=previous_name,
                                   image_path=image_path, manual_order=manual_order, expected_members=expected_members)

    @mcp.tool()
    async def wardrobe_merge_series(item_id: str, target_id: str, new_name: str = "") -> str:
        """把单品并入目标单品的系列。"""
        return await db.merge_into_series(item_id, target_id, new_name)

    @mcp.tool()
    async def wardrobe_item_record(item_id: str) -> dict:
        """读取一件衣物的完整结构化字段，包括 V2 观察和分组。"""
        item = await db.get_item(item_id)
        if item is None:
            raise ValueError("衣物不存在")
        return item
