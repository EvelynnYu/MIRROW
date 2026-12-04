"""Portable adapter tests to run after these modules are copied into lolita_wardrobe."""

from __future__ import annotations

import base64
import io
import json
from pathlib import Path
from unittest.mock import patch

from lolita_wardrobe.portable_vision import (
    _decode_image,
    _same_import,
    _selected_image,
    register_vision_tools,
)
from lolita_wardrobe.portable_weidian import _selection, register_weidian_tools


def one_pixel() -> str:
    from PIL import Image

    data = io.BytesIO()
    Image.new("RGB", (1, 1), "white").save(data, format="PNG")
    return base64.b64encode(data.getvalue()).decode("ascii")


def test_image_selection_and_content_hash_conflict():
    media = _decode_image(one_pixel())
    selected = _selected_image(
        {"photo_index": 0, "photo_kind": "screenshot", "photo_box": [0, 0, 1, 1]},
        [media],
    )
    submitted = {"name": "样衣", "category": "JSK", "package_color": None, "package_note": None, "description": None, "variant_label": None}
    same = {**submitted, "image_path": "/static/wardrobe/" + __import__("hashlib").sha256(selected[0]).hexdigest() + ".png"}
    assert _same_import(same, submitted, selected)
    assert not _same_import({**same, "description": "changed"}, submitted, selected)


def test_weidian_parts_keep_confirmed_slots():
    _good_id, _set_name, pieces = _selection(
        "123456789",
        {"good_id": "1234567", "category": "JSK", "set_name": "套装", "parts": [{"slot": 7, "category": "头饰"}]},
    )
    assert pieces[1]["key"].endswith("-p7")


class ToolRegistry:
    def __init__(self):
        self.tools = {}

    def tool(self):
        def add(function):
            self.tools[function.__name__] = function
            return function
        return add


class MemoryPhotos:
    def __init__(self):
        self.saved = []

    def save(self, media, created):
        self.saved.append(media)
        return "/static/wardrobe/test.png"


class EmptyDatabase:
    async def imported_items(self, _ids):
        return []

    async def add_imported_items(self, entries):
        return ([{"id": entry[0], **entry[1]} for entry in entries], True)


async def initialized():
    return None


def test_registered_vision_tools_submit_mock_preview_result_directly():
    registry = ToolRegistry()
    photos = MemoryPhotos()
    register_vision_tools(registry, EmptyDatabase(), initialized, photos)
    assert {"wardrobe_image_import_preview", "wardrobe_image_import_commit", "wardrobe_visual_review"} <= registry.tools.keys()
    model_result = {"drafts": [{"name": "样衣", "category": "JSK", "category_text": "JSK", "material_view": "isolated", "variant_label": "", "package_color": "", "package_note": "", "description": "", "photo_index": 0, "photo_kind": "original", "photo_box": [0, 0, 1, 1], "source_indices": [0], "review_note": ""}], "notices": []}

    class Response:
        def raise_for_status(self):
            return None

        def json(self):
            return {"choices": [{"finish_reason": "stop", "message": {"content": json.dumps(model_result)}}]}

    class Client:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return None

        async def post(self, *_args, **_kwargs):
            return Response()

    image = one_pixel()
    with patch("lolita_wardrobe.portable_vision.httpx.AsyncClient", Client), patch("lolita_wardrobe.portable_vision._vision_settings", return_value=("test-key", "https://example.invalid", "test-model")):
        preview = __import__("asyncio").run(registry.tools["wardrobe_image_import_preview"]([image]))
        result = __import__("asyncio").run(registry.tools["wardrobe_image_import_commit"](json.dumps(preview["drafts"]), [image]))
    assert result["already_imported"] is False
    assert len(preview["drafts"][0]["id"]) == 32
    assert len(photos.saved) == 1


def test_registered_weidian_tools_include_read_and_import():
    registry = ToolRegistry()
    register_weidian_tools(registry, object(), initialized, object())
    assert {"wardrobe_weidian_preview", "wardrobe_weidian_import"} <= registry.tools.keys()
