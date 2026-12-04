"""MCP transport for sharing portable v1 wardrobe cards."""

from asyncio import to_thread

from .card_format import CardDocument, CardPhotos
from .card_library import export_package, import_package, preview_package


def register_card_tools(mcp, db, ensure_init, directory):
    photos = CardPhotos(directory)

    @mcp.tool()
    async def wardrobe_card_export(item_ids: list[str]) -> dict:
        """导出所选衣物及资料图，生成可以分享和重新导入的服装卡。"""
        await ensure_init()
        return await to_thread(export_package, db.db_path, photos, item_ids)

    @mcp.tool()
    async def wardrobe_card_preview(package: dict) -> dict:
        """读取服装卡中的衣物、分组和本柜已有条目，供选择需要导入的单品。"""
        await ensure_init()

        def preview():
            return preview_package(db.db_path, CardDocument(package))

        return await to_thread(preview)

    @mcp.tool()
    async def wardrobe_card_import(package: dict, item_ids: list[str]) -> dict:
        """按服装卡中的编号导入指定单品和对应资料图，重复导入保留已有衣物。"""
        await ensure_init()

        def receive():
            return import_package(db.db_path, photos, CardDocument(package), item_ids)

        return await to_thread(receive)

    @mcp.tool()
    async def wardrobe_styling_candidates(fixed_item_ids: list[str] | None = None):
        """固定零至八件单品，返回本次候选的真实 ID、图中编号和按类别生成的候选拼图，供主模型自行搭配。"""
        import base64
        from io import BytesIO
        import json
        from uuid import uuid4
        from mcp.types import ImageContent, TextContent
        from .styling_catalog import category_pages, contact_sheets, select_candidates

        ids = fixed_item_ids or []
        if len(ids)>8 or len(ids)!=len(set(ids)):
            raise ValueError("可固定 0～8 件不同单品")
        await ensure_init()
        fixed = await db.get_items(ids) if ids else []
        if len(fixed)!=len(ids) or any(not i.get("image_path") for i in fixed):
            raise ValueError("固定单品不存在或缺图")
        inventory = []
        while True:
            page = await db.list_items(limit=200,offset=len(inventory))
            inventory.extend(page)
            if len(page)<200: break
        rows = select_candidates(fixed, inventory, uuid4().hex)
        manifest=[{"number":n,"id":i["id"],"name":i.get("name") or i.get("set_name") or "未命名",
                   "category":i["category"],"series":i.get("series_name") or "",
                   "variant":i.get("variant_label") or i.get("package_color") or i.get("primary_color") or "",
                   "fixed":i["id"] in ids} for n,i in enumerate(rows,1)]
        sheets = await to_thread(contact_sheets, rows, lambda path:BytesIO(photos.read(path)[0]), ids)
        page_for_number = {number: name for name, entries in category_pages(rows)
                           for number, _ in entries}
        for item in manifest:
            item['sheet'] = page_for_number[item['number']]
        return [TextContent(type="text",text=json.dumps(manifest,ensure_ascii=False)),
                *[ImageContent(type="image",data=base64.b64encode(data).decode("ascii"),mimeType="image/jpeg") for _,data in sheets]]
