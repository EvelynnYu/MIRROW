"""An edited image preview can be confirmed and retried against a real empty wardrobe."""
import asyncio
import base64
from io import BytesIO
import json

import httpx
from mcp.server.fastmcp import FastMCP
from PIL import Image
import pytest

from lolita_wardrobe.card_format import CardPhotos
from lolita_wardrobe.portable_vision import register_vision_tools
from lolita_wardrobe.wardrobe_db import WardrobeDB


def test_preview_confirm_retry_and_conflict(tmp_path, monkeypatch):
    for field, value in {"KEY": "synthetic", "URL": "https://example.invalid/v1/chat/completions", "MODEL": "fixture"}.items():
        monkeypatch.setenv("LOLITA_WARDROBE_VISION_" + field, value)
    image = BytesIO()
    Image.new("RGB", (18, 16), "purple").save(image, format="PNG")
    encoded = base64.b64encode(image.getvalue()).decode()
    calls = []
    def respond(req):
        calls.append(req)
        payload = json.loads(req.content)
        assert "thinking" not in payload
        if len(calls) == 2:
            raw = {
                "schema": "wardrobe_review_mvp_2",
                "ratings": {k: 8 for k in ("silhouette", "color", "theme", "balance", "completion")},
                "first_impression": "合成样图", "favorite": "颜色", "concern": "材质待确认",
                "suggestion": "核对面料", "visual_description": "紫色", "unknowns": [],
                "preview_check": {"status": "not_applicable", "differences": []},
                "weather": {"status": "not_provided", "comment": ""},
            }
            assert len([v for v in payload["messages"][1]["content"] if v["type"] == "image_url"]) == 1
            return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(raw)}, "finish_reason": "stop"}]})
        drafts = {"drafts": [{"name": "示例裙", "category": "JSK", "category_text": "JSK", "photo_kind": "screenshot",
                               "photo_box": [0, 0, 0.5, 0.5], "photo_index": 0, "source_indices": [0]}]}
        choice = {"message": {"content": json.dumps(drafts)}, "finish_reason": "stop"}
        return httpx.Response(200, json={"choices": [choice]})
    client = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: client(transport=httpx.MockTransport(respond), **kw))

    async def run():
        server = FastMCP("test-wardrobe")
        db = WardrobeDB(str(tmp_path / "test.db"))
        photos = CardPhotos(tmp_path / "images")
        register_vision_tools(server, db, db.init, photos)
        async def call(name, **kwargs):
            result = await server.call_tool(name, kwargs)
            return result[1] if isinstance(result, tuple) else json.loads(result[0].text)
        try:
            result = await call("wardrobe_image_import_preview", images=[encoded])
            assert not await db.list_items()
            drafts = result["drafts"]
            assert len(drafts) == 1 and len(drafts[0]["id"]) == 32
            drafts[0]["name"] = "已确认的示例裙"
            result = await call("wardrobe_image_import_commit", cards_json=json.dumps(drafts), images=[encoded])
            assert result["already_imported"] is False
            stored = result["items"][0]
            with Image.open(BytesIO(photos.read(stored["image_path"])[0])) as crop:
                assert crop.size == (9, 8)
            result = await call("wardrobe_image_import_commit", cards_json=json.dumps(drafts), images=[encoded])
            assert result["already_imported"] is True
            drafts[0]["name"] = "变更过的提交"
            with pytest.raises(Exception, match="不同|冲突"):
                await call("wardrobe_image_import_commit", cards_json=json.dumps(drafts), images=[encoded])
            assert len(await db.list_items()) == 1 and len(calls) == 1
            review = await call("wardrobe_visual_review", item_ids=[stored["id"]])
            assert review["status"] == "estimated" and review["score"] == 80 and len(calls) == 2
        finally:
            await db.close()
    asyncio.run(run())
