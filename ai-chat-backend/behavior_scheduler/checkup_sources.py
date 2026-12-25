"""Checkup-scoped sources; reuse live capture dependencies without multi-camera config."""
import base64
import logging
from .base_tool import BaseTool, ToolResult, ToolStatus

DEVICES = ("capture_camera",)
VISUAL_SOURCE_TOOLS = frozenset((*DEVICES, "phone_screen"))
CHECKUP_TOOLS = frozenset((*VISUAL_SOURCE_TOOLS, "phone_state", "take_screenshot", "band"))


class CheckupVisualSource(BaseTool):
    single_use = True
    parameters_schema = {
        "type": "object",
        "properties": {"analysis_prompt": {"type": "string", "description": "想留意什么"}},
        "required": [],
    }

    def __init__(self, name, owner, label="手机屏幕"):
        self.name, self.owner = name, owner
        self.label = label
        self.pro_guide = (
            f"你可以通过「{label}」看看镜头前的环境。说说想留意什么。"
            if name in DEVICES
            else "你可以看看人类伙伴手机屏幕里的内容。说说想留意什么。"
        )
        self.description = self.pro_guide

    def compile_action_text(self, instruction):
        return {"analysis_prompt": instruction.strip()}

    def get_user_facing_description(self, **kwargs):
        return self.label

    async def execute(self, analysis_prompt="", **kwargs):
        if self.name == "phone_screen":
            result = await self.owner.capture_screenshot()
            if not result or not result.get("success") or not result.get("image_url"):
                return ToolResult(ToolStatus.ERROR, "", error=(result or {}).get("error") or f"{self.label}未取得画面")
            attachment = result.get("attachment")
            if not attachment:
                from .capture_storage import attachment_for_path, save_and_get_path
                try:
                    raw = result["image_url"].split(",", 1)[1]
                    attachment = attachment_for_path(save_and_get_path("phone_screen", base64.b64decode(raw), extension="jpg"), "image/jpeg")
                except Exception as exc:
                    logging.getLogger(__name__).warning("Phone preview save failed (%s)", type(exc).__name__)
            label = result.get("label") or self.label
            image = {"source_key": self.name, "label": label, "image_url": result["image_url"], "media_kind": "screenshot"}
            if attachment:
                image["attachment"] = attachment
            return ToolResult(
                ToolStatus.SUCCESS,
                f"已取得{label}画面。",
                extra_data={"images": [image], "vision_analyzed": False, "analysis_prompt": analysis_prompt},
            )
        res = await self.owner.execute(analysis_prompt=analysis_prompt, capture_only=True)
        extra = getattr(res, "extra_data", None) or {}
        images = extra.get("images") or []
        if res.status != ToolStatus.SUCCESS or not images or not images[0].get("image_url"):
            return ToolResult(ToolStatus.ERROR, "", error=getattr(res, "error", None) or f"{self.label}未取得画面")
        first = dict(images[0])
        media_kind = "camera" if self.name in DEVICES else "screenshot"
        image = {"source_key": self.name, "label": first.get("label") or self.label, "image_url": first["image_url"], "media_kind": media_kind}
        attachment = extra.get("attachment")
        if attachment:
            image["attachment"] = attachment
        return ToolResult(
            ToolStatus.SUCCESS,
            f"已取得{image['label']}画面。",
            extra_data={"images": [image], "vision_analyzed": False, "analysis_prompt": analysis_prompt},
        )


class CheckupPhoneState(BaseTool):
    name = "phone_state"
    single_use = True
    pro_guide = "你可以了解人类伙伴手机的亮屏状态、前台应用、电量和使用记录。"
    description = pro_guide
    parameters_schema = {"type": "object", "properties": {}, "required": []}

    def __init__(self, phone):
        self.phone = phone

    def compile_action_text(self, instruction):
        return {}

    def get_user_facing_description(self, **kwargs):
        return "手机活动与使用记录"

    async def execute(self, **kwargs):
        return await self.phone.execute(include_screenshot=False)


def build_checkup_tools(registered):
    """Build the same selective registry for now, later and Wander tracking."""
    tools = {name: tool for name, tool in registered.items() if name in ("take_screenshot", "band")}
    cam = registered.get("capture_camera") or getattr(registered.get("eyes"), "_camera_tool", None)
    if cam is not None:
        tools["capture_camera"] = CheckupVisualSource("capture_camera", cam, "电脑摄像头")
    phone = registered.get("check_phone")
    if phone is not None:
        tools["phone_screen"] = CheckupVisualSource("phone_screen", phone)
        tools["phone_state"] = CheckupPhoneState(phone)
    return tools


def options_material() -> str:
    """Return single-camera sensory source guidance for self-task checkups."""
    return (
        "【视角选择说明】可用 capture_camera / eyes 查看电脑摄像头画面，"
        "take_screenshot 看电脑屏幕，phone_screen 看手机屏幕，phone_state 了解手机活动与使用记录。"
    )
