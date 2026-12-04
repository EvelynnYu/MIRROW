"""Run an offline round-trip with two stdio servers and temporary, empty wardrobes."""
import asyncio
import base64
from contextlib import asynccontextmanager
from io import BytesIO
import json
from pathlib import Path
import re
import sys
import tempfile

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from PIL import Image


@asynccontextmanager
async def wardrobe(directory):
    params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "lolita_wardrobe.server"],
        env={"LOLITA_WARDROBE_DATA_DIR": str(directory), "PYTHONUTF8": "1",
             "PYTHONDONTWRITEBYTECODE": "1"},
    )
    async with stdio_client(params) as (reader, writer):
        async with ClientSession(reader, writer) as session:
            await session.initialize()
            yield session


async def call(session, tool, **arguments):
    result = await session.call_tool(tool, arguments)
    if result.isError:
        raise RuntimeError(result.content[0].text)
    return result


def obj(result):
    return result.structuredContent or json.loads(result.content[0].text)


async def check():
    with tempfile.TemporaryDirectory() as root:
        first, second = Path(root) / "first", Path(root) / "second"
        async with wardrobe(first) as session:
            names = {tool.name for tool in (await session.list_tools()).tools}
            assert {"wardrobe_visual_review", "wardrobe_groups", "wardrobe_weidian_import"} <= names
            assert "0 items total" in (await call(session, "wardrobe_stats")).content[0].text
            data = BytesIO()
            Image.new("RGB", (16, 16), "#61427a").save(data, format="PNG")
            picture = await call(session, "wardrobe_store_photo",
                                 image_base64=base64.b64encode(data.getvalue()).decode("ascii"))
            added = await call(session, "wardrobe_add", name="示例主裙", category="JSK",
                               image_path=picture.content[0].text, is_transparent_or_crop=True,
                               details={"motifs": ["flower"]})
            item_id = re.search(r"Created item ([0-9a-f]+)", added.content[0].text).group(1)
            await call(session, "wardrobe_update", item_id=item_id, name="示例裙")
            record = obj(await call(session, "wardrobe_item_record", item_id=item_id))
            assert record["is_transparent_or_crop"] is True and record["motifs"] == ["flower"]
            await call(session, "wardrobe_save_group", kind="set", name="示例套装", member_ids=[item_id])
            await call(session, "wardrobe_score_v2", item_ids=item_id)
            blouse = await call(session, "wardrobe_add", name="示例衬衫", category="衬衫")
            blouse_id = re.search(r"Created item ([0-9a-f]+)", blouse.content[0].text).group(1)
            score = await call(session, "wardrobe_score", item_ids=f"{item_id},{blouse_id}")
            assert "Weather:" in score.content[0].text
            await call(session, "wardrobe_delete", item_id=blouse_id)
            candidates = await call(session, "wardrobe_styling_candidates", fixed_item_ids=[item_id])
            assert any(part.type == "image" for part in candidates.content)
            package = obj(await call(session, "wardrobe_card_export", item_ids=[item_id]))
            assert len(package["items"]) == len(package["images"]) == 1
        async with wardrobe(first) as session:
            assert "1 items total" in (await call(session, "wardrobe_stats")).content[0].text
        async with wardrobe(second) as session:
            await call(session, "wardrobe_card_preview", package=package)
            args = {"package": package, "item_ids": [package["items"][0]["id"]]}
            await call(session, "wardrobe_card_import", **args)
            await call(session, "wardrobe_card_import", **args)
            assert "1 items total" in (await call(session, "wardrobe_stats")).content[0].text
        print(f"OK · {len(names)} MCP tools · persistence, photo, V2 scoring and portable card exchange")


if __name__ == "__main__":
    asyncio.run(check())
