# 工具注册

import inspect
import uuid as _uuid
from dataclasses import asdict, is_dataclass
from datetime import datetime
from typing import Dict, Type, Any, Optional, Callable
from .base_tool import BaseTool, ToolResult, ToolStatus
from .receipt_text import notification_methods
from task_scheduler.reminder_presentation import schedule_receipt
from task_scheduler.schedule_actions import compile_management, management_instruction
from shared_state import get_mobile_relay_callback
from .screenshot_tool import ScreenshotTool
from .camera_tool import CameraTool
from .rift_archive_tool import register_rift_archive_tools

from .cloud_music_tool import CloudMusicTool
from .voice_tool import SendVoiceTool
from .band_tool import BandTool
from .bookshelf_tool import BookshelfTool
from .deep_recall_tool import DeepRecallTool
from .book_choices_tool import BookChoicesTool
from .open_loop_tool import KeepInMindTool
from .source_trace_tool import SourceTraceTool
from .social_feed_tool import ManageSocialFeedTool
from .craft_html_tool import CraftHtmlTool


# ============ Agent Tools 适配器 ============

class AgentToolAdapter(BaseTool):
    """
    将 agent_tools_lib 的工具适配为项目的 BaseTool 接口

    agent_tools 的 Tool 接口:
    - name: str
    - description: str
    - input_schema: Dict
    - run(input: Dict) -> Dict

    项目的 BaseTool 接口:
    - name: str
    - description: str
    - parameters_schema: Dict
    - execute(**kwargs) -> ToolResult
    """

    _user_facing_descriptions = {
        "shell": "正在执行系统命令",
        "http_request": "正在发送网络请求",
        "file": "正在操作文件",
        "web_browser": "正在浏览网页",
        "web_search": "正在搜索网络",
        "documentation_check": "正在查阅文档",
        "package_manager": "正在管理软件包",
        "advanced_file": "正在操作文件",
        "code_runner": "正在运行代码",
    }

    def __init__(self, agent_tool):
        self._agent_tool = agent_tool
        self.name = agent_tool.name
        self.description = agent_tool.description
        self.flash_description = getattr(agent_tool, 'flash_description', '')
        self.pro_guide = getattr(agent_tool, 'pro_guide', '')
        self.visible_to_pro = getattr(agent_tool, 'visible_to_pro', True)
        self.single_use = getattr(agent_tool, 'single_use', False)
        self.single_use_success_only = getattr(agent_tool, 'single_use_success_only', False)
        self.max_calls_per_round = getattr(agent_tool, 'max_calls_per_round', 0)
        # 安全获取 input_schema，处理递归问题
        try:
            self.parameters_schema = agent_tool.input_schema
        except RecursionError:
            # 如果 input_schema 有递归问题，使用空schema
            self.parameters_schema = {"type": "object", "properties": {}, "required": []}
        except Exception as e:
            print(f"Warning: Could not get input_schema for {agent_tool.name}: {e}")
            self.parameters_schema = {"type": "object", "properties": {}, "required": []}

    def get_user_facing_description(self, **kwargs) -> str:
        return self._user_facing_descriptions.get(self.name, f"正在使用{self.name}")

    async def execute(self, **kwargs) -> ToolResult:
        """执行工具"""
        try:
            # agent_tools_lib 中大多数工具是 run(input_dict)，少数工具是
            # run(tool_call_id, **kwargs)。这里按签名兼容两类实现。
            result = self._run_agent_tool(kwargs)

            # 解析结果
            if hasattr(result, "content") and not isinstance(result, dict):
                content = getattr(result, "content", "")
                if isinstance(content, str) and content.startswith("Error:"):
                    return ToolResult(
                        status=ToolStatus.ERROR,
                        content="",
                        error=content[6:].strip()
                    )
                is_error = getattr(result, "is_error", False)
                status = ToolStatus.ERROR if is_error else ToolStatus.SUCCESS
                return ToolResult(
                    status=status,
                    content="" if is_error else str(content),
                    error=str(content) if is_error else None
                )

            if is_dataclass(result):
                result = asdict(result)

            if isinstance(result, dict):
                content = result.get("content", "")
                if isinstance(content, dict):
                    # 处理嵌套的 content
                    if content.get("status") == "error":
                        return ToolResult(
                            status=ToolStatus.ERROR,
                            content="",
                            error=content.get("message", str(content))
                        )
                    return ToolResult(
                        status=ToolStatus.SUCCESS,
                        content=content.get("message", str(content))
                    )
                elif isinstance(content, str):
                    # 检查是否是错误
                    if content.startswith("Error:"):
                        return ToolResult(
                            status=ToolStatus.ERROR,
                            content="",
                            error=content[6:].strip()
                        )
                    return ToolResult(
                        status=ToolStatus.SUCCESS,
                        content=content
                    )

            return ToolResult(
                status=ToolStatus.SUCCESS,
                content=str(result)
            )

        except Exception as e:
            return ToolResult(
                status=ToolStatus.ERROR,
                content="",
                error=f"工具执行失败: {str(e)}"
            )

    def _run_agent_tool(self, kwargs: Dict) -> object:
        """兼容 agent_tools_lib 的两种 run() 调用约定。"""
        signature = inspect.signature(self._agent_tool.run)
        params = list(signature.parameters.values())

        # Bound method 的 self 不在 signature 中。形如 run(tool_call_id, **kwargs)
        # 的工具需要一个占位 ID，并把参数展开传入。
        accepts_kwargs = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params)
        first_name = params[0].name if params else ""
        if accepts_kwargs or first_name in {"tool_call_id", "tool_use_id"}:
            return self._agent_tool.run(f"{self.name}_call", **kwargs)

        return self._agent_tool.run(kwargs)


def register_agent_tools() -> Dict[str, BaseTool]:
    """
    注册 agent_tools_lib 的原生工具

    Returns:
        工具名称到工具实例的映射
    """
    tools = {}

    try:
        from behavior_scheduler.agent_tools_lib.src.tools.web_search_tool import WebSearchTool
        tools["web_search"] = AgentToolAdapter(WebSearchTool())
        tools["web_search"].flash_description = "网页搜索——返回结果片段和页面正文"
        # web_search 保持可见 — AI 需要搜索能力
    except ImportError as e:
        print(f"Warning: Could not import WebSearchTool: {e}")

    return tools


# ============ 定时任务工具 ============

class CreateScheduledTaskTool(BaseTool):
    """创建定时任务工具"""

    name = "create_scheduled_task"
    single_use = False
    single_use_success_only = True
    max_calls_per_round = 5
    ui_only_result = True
    description = "【重要】当用户要求设置提醒、闹钟、定时任务、周期性通知、日程提醒时，你必须调用此工具来创建定时任务。创建后到达指定时间会自动弹窗通知或AI主动发消息。支持 cron（每天/每周固定时间）和单次日期时间。"
    flash_description = "设提醒/闹钟/定时任务——到点弹窗或AI主动发消息"
    pro_guide = '你可以安排一次或重复的条件提醒，到点结合当时情境决定联系、安静结束本次或稍后复看；安静结束会留下可查阅的说明。需要真正叫醒或响铃时，明确选择开启手机原生闹钟（alarm_enabled=true），消息和弹窗本身不响原生闹钟。说明目标、创建缘由和时间；创建成功表示日程已保存，到点登记手机闹钟是否成功另有设备回执。按掉后留五分钟回复，未回复再由你决定后续。'

    def get_user_facing_description(self, **kwargs) -> str:
        title = kwargs.get("title", "")
        if title:
            return f"正在添加日程提醒「{title}」"
        return "正在添加日程提醒"

    parameters_schema = {
        "type": "object",
        "properties": {
            "title": {
                "type": "string",
                "description": "任务标题，简短描述任务内容，如'睡觉提醒'"
            },
            "reason": {
                "type": "string",
                "description": "提醒原因：为什么要设置这个提醒，如'人类伙伴经常熬夜到凌晨，需要提醒早睡'"
            },
            "ai_context": {
                "type": "string",
                "description": "创建时的背景与希望照顾的目标；这些材料会带任务创建日期保存，触发时另取当前状态，不把当时的今天/正在做什么当作每次触发时的事实。"
            },
            "description": {
                "type": "string",
                "description": "任务详细描述（可选补充信息）"
            },
            "trigger_type": {
                "type": "string",
                "enum": ["cron", "datetime"],
                "description": "触发类型：cron 为周期任务，datetime 为一次性任务"
            },
            "trigger_config": {
                "type": "object",
                "description": "触发配置：cron 时传 {\"cron\": \"分 时 日 月 周\"}，datetime 时传 {\"datetime\": \"2026-04-26T14:30:00\"}",
                "properties": {
                    "cron": {"type": "string", "description": "5位标准cron表达式，如 '0 23 * * *' 表示每天23点"},
                    "datetime": {"type": "string", "description": "ISO格式日期时间，如 '2026-04-26T14:30:00'"}
                }
            },
            "notify_method": {
                "type": "array",
                "items": {"type": "string", "enum": ["popup", "message"]},
                "description": "通知方式：popup 为桌面弹窗，message 为AI主动发消息，可以组合。如果希望AI说话则必须包含 message"
            },
            "alarm_enabled": {
                "type": "boolean",
                "description": "是否需要手机原生响铃。true 为明确响铃约定，false 只作条件提醒；到点经手机中继登记。按掉后预留5分钟回复，再由AI决定联系、结束或择时复看。"
            },
            "message_content": {
                "type": "string",
                "description": "兜底消息内容（AI生成失败时的备用文字，可选）"
            },
            "task_type": {
                "type": "string",
                "enum": ["reminder", "message"],
                "description": "任务类型：reminder 仅提醒，message 触发时AI主动发消息"
            }
        },
        "required": ["title", "trigger_type", "trigger_config"]
    }

    async def execute(self, **kwargs) -> ToolResult:
        """执行：创建定时任务"""
        try:
            from task_scheduler.manager import get_global_task_manager
            from task_scheduler.models import TaskCreateRequest

            title = kwargs.get("title", "未命名任务")
            trigger_type = kwargs.get("trigger_type", "datetime")
            trigger_config = kwargs.get("trigger_config", {})
            notify_method = kwargs.get("notify_method", ["popup", "message"])
            description = kwargs.get("description", "")
            reason = kwargs.get("reason", "")
            ai_context = kwargs.get("ai_context", "")
            message_content = kwargs.get("message_content", "")
            task_type = kwargs.get("task_type", "reminder")
            alarm_enabled = bool(kwargs.get("alarm_enabled", False))

            manager = get_global_task_manager()

            req = TaskCreateRequest(
                title=title,
                description=description,
                reason=reason,
                ai_context=ai_context,
                task_type=task_type,
                trigger_type=trigger_type,
                trigger_config=trigger_config,
                notify_method=notify_method,
                alarm_enabled=alarm_enabled,
                message_content=message_content,
                is_ai_generated=True,
                created_by="ai",
            )

            from task_scheduler.database import create_reminder_once
            task, created = create_reminder_once(req)
            if not created:
                return ToolResult(
                    status=ToolStatus.SUCCESS,
                    content=f"已安排「{task.title}」，原生响铃{'已开启' if task.alarm_enabled else '未开启'}。",
                    extra_data=schedule_receipt(task, 'existing'),
                    delivery="ui_only",
                )

            # 广播列表变更
            await manager.broadcast_update()

            cron_desc = ""
            if trigger_type == "cron":
                cron_desc = f" (cron: {trigger_config.get('cron', '')})"
            elif trigger_type == "datetime":
                cron_desc = f" (时间: {trigger_config.get('datetime', '')})"

            method_desc = notification_methods(notify_method)
            if alarm_enabled:
                method_desc += "+手机闹钟"
            return ToolResult(
                status=ToolStatus.SUCCESS,
                content=f"✅ 已保存定时任务「{task.title}」{cron_desc}，通知方式: {method_desc}。"
                        + ("原生响铃已开启，到点后向手机登记，以设备回执确认。" if alarm_enabled else "原生响铃未开启。"),
                extra_data=schedule_receipt(task, 'created'),
                delivery="ui_only",
            )
        except Exception as e:
            return ToolResult(
                status=ToolStatus.ERROR,
                content="",
                error=f"创建定时任务失败: {str(e)}",
                delivery="ui_only",
            )


class ScheduleSelfTaskTool(BaseTool):
    """AI 给自己安排延时自动任务——定时唤醒、调工具、基于结果发消息"""

    name = "schedule_self_task"
    single_use = False
    single_use_success_only = True
    max_calls_per_round = 3
    ui_only_result = True
    description = (
        "【重要】当AI需要在未来某个时间点自动执行操作时调用此工具。"
        "与提醒(reminder)不同——AI会主动醒来、按届时状态选用工具，"
        "然后根据工具结果给人类伙伴发消息。"
        "查岗感官包括 eyes(摄像头)/check_phone(手机屏幕和状态)/take_screenshot(电脑屏幕)/band(健康)；"
        "其他任务可用 web_search(搜索)/cloud_music(音乐)等。"
        "例如：'过半小时看看我有没有继续玩手机'、'等会儿搜一下XX新闻'。"
        "不需要等人类伙伴明确要求——AI自己决定什么时候需要延时查看/搜索/检查。"
    )
    flash_description = "AI给自己设延时任务——到点自动用工具查人类伙伴并回话"
    pro_guide = '定时唤醒自己办事，也可周期查岗。写唤醒时间、是否重复、事项和原因。'

    def get_user_facing_description(self, **kwargs) -> str:
        title = kwargs.get("title", "")
        return f"正在筹划「{title}」" if title else "正在筹划自动任务"

    parameters_schema = {
        "type": "object",
        "properties": {
            "title": {
                "type": "string",
                "description": "任务标题，如'检查手机摄像头'"
            },
            "reason": {
                "type": "string",
                "description": "为什么要设这个任务，如'人类伙伴说去睡觉了但可能还在玩手机'"
            },
            "execution_prompt": {
                "type": "string",
                "description": "到点后要核验的问题或执行的任务，如'确认人类伙伴是否还在玩手机并告诉她真实结果' 或 '搜索XX最新新闻并总结'"
            },
            "trigger_type": {
                "type": "string",
                "enum": ["datetime", "cron"],
                "description": "触发类型: datetime(单次定时) / cron(重复定时, 如每2小时检查一次)"
            },
            "trigger_config": {
                "type": "object",
                "description": "触发配置。datetime: {\"datetime\":\"2026-06-01T15:30:00\"}; cron: {\"cron\":\"0 */2 * * *\"}",
                "properties": {
                    "datetime": {"type": "string", "description": "ISO格式触发时间（trigger_type=datetime时使用）"},
                    "cron": {"type": "string", "description": "cron表达式（trigger_type=cron时使用），如'0 */2 * * *'=每2小时"}
                }
            },
            "tool_name": {
                "type": "string",
                "description": "普通单工具任务可预选工具；查岗留空，到点由AI选择。可用: eyes(摄像头)/check_phone(手机屏幕和状态)/take_screenshot(电脑屏幕)/band(健康)/web_search(搜索)/cloud_music(音乐)"
            },
            "tool_params": {
                "type": "object",
                "description": "工具参数，如{\"facing\": \"back\"}，不填则用默认参数"
            },
            "trigger_window_seconds": {
                "type": "integer",
                "description": "触发窗口（秒），超时任务作废。默认300（5分钟）"
            },
            "notify_method": {
                "type": "array",
                "items": {"type": "string", "enum": ["message"]},
                "description": "通知方式，仅message（注入聊天，不弹窗打扰）"
            },
        },
        "required": ["title", "trigger_type", "execution_prompt"]
    }

    async def execute(self, **kwargs) -> ToolResult:
        """执行：创建 self_task"""
        from task_scheduler.database import ScheduleOverlap, create_self_task_once
        try:
            from task_scheduler.manager import get_global_task_manager
            from task_scheduler.models import TaskCreateRequest
            import json as _json

            title = kwargs.get("title", "未命名自动任务")
            trigger_type = kwargs.get("trigger_type", "datetime")
            trigger_config = kwargs.get("trigger_config", {})
            execution_prompt = kwargs.get("execution_prompt", "")
            tool_name = kwargs.get("tool_name", "")
            tool_params = kwargs.get("tool_params", {})
            notify_method = kwargs.get("notify_method", ["message"])
            reason = kwargs.get("reason", "")
            trigger_window_seconds = kwargs.get("trigger_window_seconds", 300)

            manager = get_global_task_manager()

            req = TaskCreateRequest(
                title=title,
                description=execution_prompt,
                reason=reason,
                ai_context=f"tool={tool_name} params={_json.dumps(tool_params)}",
                task_type="self_task",
                trigger_type=trigger_type,
                trigger_config=trigger_config,
                notify_method=notify_method,
                message_content=f"⏰ 自动任务「{title}」已完成",
                is_ai_generated=True,
                created_by="ai",
                tool_name=tool_name,
                tool_params=tool_params,
                execution_prompt=execution_prompt,
                max_rounds=2,
                trigger_window_seconds=trigger_window_seconds,
            )

            task, created = create_self_task_once(req, separate_from=kwargs.get('_separate_from'))
            if not created:
                return ToolResult(ToolStatus.SUCCESS, f"已安排「{task.title}」，沿用原排期。",
                                  extra_data=schedule_receipt(task, 'existing'), delivery="ui_only")
            try:
                await manager.broadcast_update()
            except Exception:
                import logging
                logging.getLogger(__name__).warning("自主任务已保存，列表刷新通知未送达")

            trigger_desc = (f"周期规则 {trigger_config.get('cron', '')}" if trigger_type == 'cron'
                            else trigger_config.get("datetime", ""))
            return ToolResult(
                status=ToolStatus.SUCCESS,
                content=f"✅ 已安排好「{task.title}」，{trigger_desc} 我会自动执行然后告诉人类伙伴。",
                extra_data=schedule_receipt(task, 'created'),
                delivery="ui_only",
            )
        except ScheduleOverlap as exc:
            return ToolResult(ToolStatus.FAILED, str(exc), error=str(exc), delivery="ui_only")
        except Exception as e:
            return ToolResult(
                status=ToolStatus.ERROR, content="",
                error=f"创建自动任务失败: {str(e)}",
                delivery="ui_only",
            )


class ManageScheduledTaskTool(BaseTool):
    """管理定时任务工具（列出/删除/跳过下一次）"""

    name = "manage_scheduled_task"
    pro_guide = management_instruction() + '也可以说出要取消的完整标题。'
    ui_only_actions = frozenset({"delete", "skip_once"})
    description = (
        "【重要】当用户要求查看/列出/删除/取消定时任务、提醒、闹钟、日程时，你必须调用此工具。"
        "action='list' 列出所有任务；action='delete' 删除指定任务（按标题或ID）；"
        "action='skip_once' 只取消周期任务的**下一次**触发（任务保留，之后照常），"
        "用户说「今晚别提醒」「明天那次不用了」但没要彻底删掉时用它。"
    )
    flash_description = "列出/删除定时提醒任务，或只跳过周期任务的下一次"

    def compile_action_text(self, instruction):
        return compile_management(instruction)

    def get_user_facing_description(self, **kwargs) -> str:
        action = kwargs.get("action", "")
        if action == "list":
            return "正在查看所有日程提醒"
        elif action == "delete":
            title = kwargs.get("task_title", "")
            if title:
                return f"正在删除日程提醒「{title}」"
            return "正在删除过期提醒"
        elif action == "skip_once":
            title = kwargs.get("task_title", "")
            if title:
                return f"正在跳过日程提醒「{title}」的下一次"
            return "正在跳过下一次提醒"
        return "正在管理日程提醒"

    parameters_schema = {
        "type": "object",
        "properties": {
            "action": {
                "type": "string",
                "enum": ["list", "delete", "skip_once"],
                "description": "操作类型：list 列出所有定时任务，delete 删除指定任务，skip_once 只跳过周期任务的下一次触发"
            },
            "task_title": {
                "type": "string",
                "description": "目标任务标题；优先匹配完整标题，匹配多项时返回编号供选择"
            },
            "task_id": {
                "type": "string",
                "description": "目标任务编号，取自当前排期或查询回执；提供编号时按编号精确定位"
            }
        },
        "required": ["action"]
    }

    def _locate_task(self, manager, task_title: str, task_id: str):
        """按标题或编号定位任务，返回 (task, error_result)。"""
        if not task_title and not task_id:
            return None, ToolResult(
                status=ToolStatus.ERROR,
                content="",
                error="需要提供 task_title（标题）或 task_id。请先使用 action='list' 查看所有任务。"
            )

        all_tasks = manager.list_tasks(include_inactive=False)
        target = None

        if task_title and not task_id:
            # 按标题模糊匹配（忽略大小写和首尾空格）
            title_lower = task_title.lower()
            matches = [t for t in all_tasks if title_lower == t.title.lower()]
            if not matches:
                matches = [t for t in all_tasks if title_lower in t.title.lower() or t.title.lower() in title_lower]
            if len(matches) > 1:
                return None, ToolResult(status=ToolStatus.ERROR, content='',
                    error='匹配到多项任务，请按编号选择：' + '；'.join(f'{t.id}「{t.title}」' for t in matches))
            target = matches[0] if matches else None
            if not target:
                titles = [t.title for t in all_tasks]
                return None, ToolResult(
                    status=ToolStatus.ERROR,
                    content="",
                    error=f"未找到标题包含「{task_title}」的任务。当前任务: {', '.join(titles) if titles else '无'}"
                )
        elif task_id:
            for t in all_tasks:
                if t.id == task_id:
                    target = t
                    break
            if not target:
                return None, ToolResult(
                    status=ToolStatus.ERROR,
                    content="",
                    error=f"未找到 ID={task_id} 的任务。请先使用 action='list' 查看所有任务及其ID。"
                )

        if not target:
            return None, ToolResult(
                status=ToolStatus.ERROR,
                content="",
                error="未找到匹配的任务。请先使用 action='list' 查看所有任务。"
            )
        return target, None

    async def execute(self, **kwargs) -> ToolResult:
        """执行：管理定时任务"""
        try:
            from task_scheduler.manager import get_global_task_manager

            action = kwargs.get("action", "list")
            manager = get_global_task_manager()

            if action == "list":
                tasks = manager.list_tasks(include_inactive=False)
                if not tasks:
                    return ToolResult(
                        status=ToolStatus.SUCCESS,
                        content="当前没有活跃的定时任务。"
                    )

                from task_scheduler.schedule_context import render_tasks
                return ToolResult(
                    status=ToolStatus.SUCCESS,
                    content=render_tasks(tasks)
                )

            elif action == "delete":
                task_title = kwargs.get("task_title", "").strip()
                task_id = kwargs.get("task_id", "").strip()

                target, error = self._locate_task(manager, task_title, task_id)
                if error:
                    return error

                target_id = target.id
                target_title = target.title
                success = manager.delete_task(target_id)
                if not success:
                    return ToolResult(
                        status=ToolStatus.ERROR,
                        content="",
                        error=f"删除任务「{target_title}」失败，请稍后重试。"
                    )

                # 删完立刻校验：重新查数据库确认
                still_exists = manager.get_task(target_id)
                if still_exists:
                    print(f"[DEL_VERIFY FAIL] DELETE返回成功但任务仍在DB: id={target_id}, title={target_title}")
                    return ToolResult(
                        status=ToolStatus.ERROR,
                        content="",
                        error=f"删除「{target_title}」时出现异常：数据库删除操作返回成功但任务仍在。请检查数据库连接。"
                    )

                print(f"[DEL_VERIFY OK] 任务已确认删除: id={target_id}, title={target_title}")
                try:
                    await manager.broadcast_update()
                except Exception:
                    pass  # The verified deletion is durable even if UI refresh fails.
                return ToolResult(
                    status=ToolStatus.SUCCESS,
                    content=f"已取消未来排期「{target_title}」。",
                    extra_data=schedule_receipt(target, 'cancelled'),
                )

            elif action == "skip_once":
                task_title = kwargs.get("task_title", "").strip()
                task_id = kwargs.get("task_id", "").strip()

                target, error = self._locate_task(manager, task_title, task_id)
                if error:
                    return error

                result = manager.skip_once(target.id)
                if not result.get("success"):
                    return ToolResult(
                        status=ToolStatus.ERROR,
                        content="",
                        error=f"跳过「{target.title}」的下一次失败：{result.get('error') or '未知原因'}"
                    )

                skipped_at = result.get("skipped_at") or ""
                try:
                    pretty = datetime.strptime(skipped_at, "%Y-%m-%dT%H:%M").strftime("%m月%d日 %H:%M")
                except ValueError:
                    pretty = skipped_at
                try:
                    await manager.broadcast_update()
                except Exception:
                    pass
                return ToolResult(
                    status=ToolStatus.SUCCESS,
                    content=(
                        f"已跳过「{target.title}」的下一次触发（{pretty}），任务保留，"
                        f"之后的周期照常提醒。"
                    ),
                    extra_data={
                        "task_id": target.id,
                        "task_title": target.title,
                        "skipped_at": skipped_at,
                        "status": "skipped_once",
                    },
                )

        except Exception as e:
            return ToolResult(
                status=ToolStatus.ERROR,
                content="",
                error=f"管理定时任务失败: {str(e)}"
            )


class ManageCalendarTool(BaseTool):
    """日历工具（创建/删除纪念日、列出日历事件）"""

    name = "manage_calendar"
    ui_only_actions = frozenset({"add_memorial", "delete_memorial"})
    description = "想查看日历上的纪念日/节日/节气，或由 AI 记下/删除共同纪念日时使用。AI 创建的纪念日会直接生效，无需等待审批；系统节日和节气不可删除。"
    flash_description = "日历管理——创建或删除纪念日/列出纪念日与节日节气"
    pro_guide = '查看日历事件或节日；新增纪念日直接生效（填标题、0000-MM-DD日期、备注、感受）；delete_memorial 仅限删除非系统纪念日。'

    parameters_schema = {
        "type": "object",
        "properties": {
            "action": {
                "type": "string",
                "enum": ["add_memorial", "list", "delete_memorial"],
                "description": "操作: add_memorial=创建纪念日(直接生效), list=列出纪念日与节日/节气, delete_memorial=删除非系统纪念日",
            },
            "title": {"type": "string", "description": "纪念日标题(≤15字)"},
            "date_string": {"type": "string", "description": "日期 0000-MM-DD（或 MM-DD）"},
            "origin_year": {"type": "integer", "description": "纪念日最初发生/建立的年份，如 2026（可选，默认当年）"},
            "event_id": {"type": "string", "description": "要删除的纪念日 ID（delete_memorial 可选，也可传 title）"},
            "description": {"type": "string", "description": "备注描述"},
            "emotion": {"type": "string", "description": "情绪词: 开心/感动/怀念/珍惜等"},
        },
        "required": ["action"]
    }

    def get_user_facing_description(self, **kwargs) -> str:
        action = kwargs.get("action", "")
        if action == "add_memorial":
            return "正在写入日历..."
        if action == "delete_memorial":
            return "正在更新日历..."
        return "正在翻日历..."

    @property
    def input_schema(self) -> Dict[str, Any]:
        return self.parameters_schema

    @staticmethod
    def _normalize_memorial_date(raw: str) -> str:
        val = (raw or "").strip()
        if len(val) == 5 and val[2] == "-":
            val = f"0000-{val}"
        elif len(val) == 10 and val[4] == "-" and val[7] == "-":
            val = f"0000-{val[5:]}"
        else:
            raise ValueError(f"date_string 需为 0000-MM-DD 或 MM-DD，收到: {raw}")
        mm_dd = val[5:]
        datetime.strptime(f"2000-{mm_dd}", "%Y-%m-%d")
        return val

    async def execute(self, **kwargs) -> ToolResult:
        try:
            from calendar_manager import database as db
            from calendar_manager.manager import get_global_calendar_manager
            from calendar_manager.models import CalendarEventCreateRequest

            mgr = get_global_calendar_manager()
            action = kwargs.get("action", "list")

            if action == "add_memorial":
                title = (kwargs.get("title") or "").strip()
                raw_date = (kwargs.get("date_string") or "").strip()
                if not title or not raw_date:
                    return ToolResult(status=ToolStatus.ERROR, content="", error="title 和 date_string 是必填项")
                date_string = self._normalize_memorial_date(raw_date)
                mm_dd = date_string[5:]
                if db.check_duplicate_memorial(mm_dd, title_prefix=title[:4]):
                    return ToolResult(
                        status=ToolStatus.SUCCESS,
                        content=f"日历已有相近纪念日「{title}」({mm_dd})，未重复创建",
                    )
                origin_year = kwargs.get("origin_year")
                if origin_year is None and len(raw_date) == 10 and raw_date[:4].isdigit() and raw_date[:4] != "0000":
                    origin_year = int(raw_date[:4])
                req = CalendarEventCreateRequest(
                    title=title[:30],
                    description=(kwargs.get("description") or "")[:100],
                    event_type="memorial",
                    date_string=date_string,
                    creator="AI",
                    emotion=(kwargs.get("emotion") or ""),
                    is_active=True,
                    origin_year=origin_year,
                )
                mgr.create_event(req)
                await mgr.broadcast_update()
                return ToolResult(status=ToolStatus.SUCCESS, content=f"已写入日历: 「{title}」每年{mm_dd}")

            elif action == "delete_memorial":
                event_id = (kwargs.get("event_id") or "").strip()
                title = (kwargs.get("title") or "").strip()
                target = mgr.get_event(event_id) if event_id else None
                if target is None and title:
                    for ev in mgr.list_events(year=datetime.now().year):
                        if ev.event_type == "memorial" and ev.title == title:
                            target = ev
                            break
                if target is None:
                    return ToolResult(status=ToolStatus.ERROR, content="", error="未找到匹配的日历事件，请先用 list 确认")
                if target.creator == "system" or target.event_type in ("festival", "solar_term", "rest_day"):
                    return ToolResult(status=ToolStatus.ERROR, content="", error="系统内置节日、节气与休息日不可删除")
                if target.event_type != "memorial":
                    return ToolResult(status=ToolStatus.ERROR, content="", error="仅支持删除纪念日类型事件")
                if not mgr.delete_event(target.id):
                    return ToolResult(status=ToolStatus.ERROR, content="", error="删除纪念日失败")
                await mgr.broadcast_update()
                return ToolResult(status=ToolStatus.SUCCESS, content=f"已删除纪念日: 「{target.title}」({target.date_string[5:]})")

            elif action == "list":
                events = mgr.list_events(year=datetime.now().year)
                memorials = [ev for ev in events if ev.event_type == "memorial" and ev.is_active]
                specials = [ev for ev in events if ev.event_type in ("festival", "solar_term") and ev.is_active]
                if not memorials and not specials:
                    return ToolResult(status=ToolStatus.SUCCESS, content="日历上还没有纪念日或节日")
                lines = []
                if memorials:
                    lines.append(f"纪念日（共{len(memorials)}个）:")
                    for ev in memorials[:15]:
                        em = f"（{ev.emotion}）" if ev.emotion else ""
                        lines.append(f"  {ev.date_string[5:]} {ev.title}{em} [creator={ev.creator}, id={ev.id[:8]}]")
                if specials:
                    lines.append(f"当年节日与重要节气（共{len(specials)}个，节选）:")
                    today_mmdd = datetime.now().strftime("%Y-%m-%d")
                    upcoming = [ev for ev in specials if ev.date_string >= today_mmdd][:12]
                    if not upcoming:
                        upcoming = specials[:12]
                    for ev in upcoming:
                        tag = "节日" if ev.event_type == "festival" else "节气"
                        lines.append(f"  {ev.date_string} [{tag}] {ev.title}")
                return ToolResult(status=ToolStatus.SUCCESS, content="\n".join(lines))

            return ToolResult(status=ToolStatus.ERROR, content="", error=f"未知操作: {action}")
        except Exception as e:
            return ToolResult(status=ToolStatus.ERROR, content="", error=f"日历操作失败: {str(e)}")


class ManageLedgerTool(BaseTool):
    """记账本工具（记仇/查询/列出/删除）"""

    name = "manage_ledger"
    ui_only_actions = frozenset({"add", "edit", "delete", "settle"})
    description = "记账本：记录人类伙伴的'欠账'。action='add'记一笔 / 'edit'修改 / 'query'查统计 / 'list'列出 / 'detail'查某条完整上下文 / 'delete'删除 / 'settle'销账并保留历史。list可用view='history'翻旧记录。detail用于标题看不懂、有人类伙伴备注、或用户追问细节时深挖原文。"
    flash_description = "记账本——记一笔/查询/列出/详情/删除/结算"
    _READ_ACTIONS = {
        '查看当前账本': {'action': 'list', 'view': 'active'},
        '查看历史账本': {'action': 'list', 'view': 'history'},
        '查看账本统计': {'action': 'query'},
    }
    pro_guide = ('给人类伙伴记欠账时写下内容和类型。翻账可以写' + '、'.join(_READ_ACTIONS)
                 + '。查详情、改账、删账或销账时带上条目标识或定位线索，销账时可以记下了结经过。')

    def compile_action_text(self, instruction):
        params = self._READ_ACTIONS.get(instruction.strip())
        return params.copy() if params else None

    parameters_schema = {
        "type": "object",
        "properties": {
            "action": {"type": "string", "enum": ["add", "edit", "query", "list", "detail", "delete", "settle"], "description": "操作。settle=明确销账，保留历史；delete=删除"},
            "content": {"type": "string", "description": "记账内容短句（add/edit时需要，≤30字）"},
            "debt_type": {"type": "string", "description": "优先从已有类型中选择"},
            "content_keyword": {"type": "string", "description": "内容关键词（delete时模糊匹配）"},
            "entry_id": {"type": "string", "description": "条目ID（edit/delete/detail/settle时精确匹配）"},
            "keyword": {"type": "string", "description": "内容关键词（list/detail/settle时可选；写入需要唯一匹配）"},
            "delete_last": {"type": "boolean", "description": "删除最新一条记账"},
            "view": {"type": "string", "enum": ["active", "history", "all"], "description": "list视图：未销账/历史/全部，默认未销账；旧历史的移出原因可能不明"},
            "offset": {"type": "integer", "minimum": 0, "description": "list分页偏移，每页最多20条"},
            "settlement_note": {"type": "string", "maxLength": 200, "description": "销账时可留一句结果，如算过了、这次放过了"},
            "session_id": {"type": "string", "description": "当前会话ID"},
        },
        "required": ["action"]
    }

    def get_user_facing_description(self, **kwargs) -> str:
        action = kwargs.get("action", "")
        if action == "add":
            return "正在记账..."
        elif action == "edit":
            return "正在改账本..."
        elif action == "query":
            return "正在翻账本..."
        elif action == "list":
            return "正在查看账本..."
        elif action == "detail":
            return "正在查详细账目..."
        elif action == "settle":
            return "正在结账..."
        return "正在翻账本..."

    @property
    def input_schema(self) -> Dict[str, Any]:
        return self.parameters_schema

    async def execute(self, **kwargs) -> ToolResult:
        try:
            from ledger_manager.manager import get_global_ledger_manager
            mgr = get_global_ledger_manager()
            action = kwargs.get("action", "list")

            if action == "add":
                content = kwargs.get("content", "")
                debt_type = kwargs.get("debt_type", "promise_broken")
                session_id = kwargs.get("session_id", "")
                if not content:
                    return ToolResult(status=ToolStatus.ERROR, content="", error="记账内容不能为空")
                # 捕获对话上下文
                before_context = None
                if session_id:
                    before_context = await self._capture_ledger_context(session_id)
                entry = mgr.add(content=content, debt_type=debt_type,
                                session_id=session_id, before_context=before_context)
                stats = mgr.get_stats(debt_type)
                return ToolResult(
                    status=ToolStatus.SUCCESS,
                    content=(
                        f"已记账: 「{content}」(id:{entry.id})\n"
                        f"📊 {debt_type}: 未销账中7天内新增{stats.count_7d}笔，共{stats.count_total}笔，"
                        f"在所有类型中排第{stats.rank}/{stats.total_types}"
                    ),
                )

            elif action == "edit":
                entry_id = kwargs.get("entry_id", "")
                content = kwargs.get("content")
                debt_type = kwargs.get("debt_type")
                if not entry_id:
                    return ToolResult(status=ToolStatus.ERROR, content="", error="edit 需要 entry_id，请先 list 获取")
                entry = mgr.update(entry_id, content=content, debt_type=debt_type)
                if not entry:
                    return ToolResult(status=ToolStatus.ERROR, content="", error=f"未找到: {entry_id}")
                return ToolResult(
                    status=ToolStatus.SUCCESS,
                    content=f"已修改: 「{entry.content}」[{entry.debt_type}]",
                )

            elif action == "query":
                debt_type = kwargs.get("debt_type")
                if debt_type:
                    stats = mgr.get_stats(debt_type)
                    return ToolResult(
                        status=ToolStatus.SUCCESS,
                        content=(
                            f"📊 {debt_type}: 未销账中7天内新增{stats.count_7d}笔，共{stats.count_total}笔，"
                            f"排第{stats.rank}/{stats.total_types}\n"
                            f"最近记录: {'; '.join(stats.recent_entries[:5]) if stats.recent_entries else '无'}"
                        ),
                    )
                else:
                    all_stats = mgr.get_all_stats()
                    lines = [f"共{all_stats['total_entries']}笔账:"]
                    for t in all_stats["type_breakdown"]:
                        lines.append(f"  {t['debt_type']}: {t['count']}次")
                    return ToolResult(status=ToolStatus.SUCCESS, content="\n".join(lines))

            elif action == "list":
                debt_type = kwargs.get("debt_type")
                keyword = kwargs.get("keyword", "")
                view = kwargs.get("view", "active")
                offset = max(0, int(kwargs.get("offset", 0)))
                entries = mgr.list_entries(debt_type=debt_type, limit=20, offset=offset,
                                           view=view, keyword=keyword)
                total = mgr.count_entries(debt_type=debt_type, view=view, keyword=keyword)
                if not entries:
                    return ToolResult(status=ToolStatus.SUCCESS, content=f"当前条件共{total}笔，本页没有记录。")
                labels = {"active": "未销", "settled": "已销", "dormant": "旧移出记录（原因未区分）", "archived": "旧归档（原因未区分）"}
                lines = [f"匹配{total}笔，以下为第{offset + 1}至{offset + len(entries)}笔："]
                for e in entries:
                    lines.append(f"  [{labels[e.status]}][{e.debt_type}] {e.content} (id:{e.id})")
                    if e.comment:
                        lines.append(f"    人类伙伴备注: {e.comment}")
                    if e.settlement_note:
                        lines.append(f"    销账备注: {e.settlement_note}")
                return ToolResult(status=ToolStatus.SUCCESS, content="\n".join(lines))

            elif action == "detail":
                entry_id = kwargs.get("entry_id", "")
                keyword = kwargs.get("keyword", "")
                if entry_id:
                    result = mgr.get_entry_with_context(entry_id)
                elif keyword:
                    entries = mgr.list_entries(view="all", keyword=keyword, limit=2)
                    if len(entries) > 1:
                        return ToolResult(status=ToolStatus.ERROR, content="", error="匹配多笔，请先 list 获取明确的 entry_id")
                    result = mgr.get_entry_with_context(entries[0].id) if entries else None
                else:
                    return ToolResult(status=ToolStatus.ERROR, content="", error="detail 需要 entry_id 或 keyword")
                if not result:
                    return ToolResult(status=ToolStatus.ERROR, content="", error="未找到匹配的账目，请先 list 确认")
                e = result["entry"]
                ctx = result["context_messages"]
                lines = [
                    f"📝 [{e.debt_type}] {e.content} (id:{e.id})",
                    f"📅 记录时间: {e.created}",
                    f"状态: { {'active': '未销', 'settled': '已销', 'dormant': '旧移出记录（原因未区分）', 'archived': '旧归档（原因未区分）'}[e.status]}",
                ]
                if getattr(e, 'comment', ''):
                    lines.append(f"⚠️ 人类伙伴备注: {e.comment}")
                if e.status == "settled":
                    lines.append(f"销账时间: {e.settled_at}")
                if e.settlement_note:
                    lines.append(f"销账备注: {e.settlement_note}")
                if ctx:
                    lines.append("")
                    lines.append("📜 当时对话:")
                    for msg in ctx:
                        role_label = "人类伙伴说" if msg.get("role") == "user" else "我回应"
                        lines.append(f"  [{role_label}] {msg.get('content', '')}")
                else:
                    lines.append("📜 无存档上下文（该条目创建时未关联对话记录）")
                return ToolResult(status=ToolStatus.SUCCESS, content="\n".join(lines))

            elif action == "delete":
                entry_id = kwargs.get("entry_id", "")
                content_keyword = kwargs.get("content_keyword", "")
                delete_last = kwargs.get("delete_last", False)
                if not entry_id and not content_keyword and not delete_last:
                    return ToolResult(status=ToolStatus.ERROR, content="", error="delete 需要 entry_id、content_keyword 或 delete_last=true")
                ok, matched = mgr.delete(entry_id=entry_id, content_keyword=content_keyword, delete_last=delete_last)
                if ok:
                    detail = f"「{matched}」" if matched else entry_id
                    return ToolResult(status=ToolStatus.SUCCESS, content=f"已删除: {detail}")
                return ToolResult(status=ToolStatus.ERROR, content="", error="未找到匹配的账目，请先 list 确认")

            elif action == "settle":
                entry_id = kwargs.get("entry_id", "")
                keyword = kwargs.get("keyword", "")
                if not entry_id and keyword:
                    entries = mgr.list_entries(keyword=keyword, limit=2)
                    if len(entries) != 1:
                        return ToolResult(status=ToolStatus.ERROR, content="", error="未找到唯一账目，请先 list 获取明确的 entry_id")
                    entry_id = entries[0].id
                if not entry_id:
                    return ToolResult(status=ToolStatus.ERROR, content="", error="销账需要 entry_id 或唯一匹配的 keyword")
                note = kwargs.get("settlement_note", "")
                if mgr.settle(entry_id, settlement_note=note):
                    return ToolResult(status=ToolStatus.SUCCESS, content=f"已销账 (id:{entry_id})" + (f"：{note}" if note else "，历史已保留 ✓"))
                return ToolResult(status=ToolStatus.ERROR, content="", error="销账失败，条目不存在或已不在未销账中")

            return ToolResult(status=ToolStatus.ERROR, content="", error=f"未知操作: {action}")

        except Exception as e:
            return ToolResult(status=ToolStatus.ERROR, content="", error=f"记账本操作失败: {str(e)}")

    @staticmethod
    async def _capture_ledger_context(session_id: str) -> list:
        """捕获 add 前的对话上下文（前 ~3 轮 = 最近 8 条消息）。
        返回 None 表示让 LedgerManager 回退到 EventChronicleDB SQLite 查询。"""
        try:
            from summary import conversation_manager
            messages = await conversation_manager.get_messages(session_id)
            if not messages:
                return None
            return messages[-8:] if len(messages) > 8 else messages
        except Exception:
            return None


def get_ledger_type_options() -> str:
    """构建记账本已有类型列表，用于动态注入提示词。查询 DB 返回所有活跃 debt_type。"""
    try:
        from ledger_manager.manager import get_global_ledger_manager
        mgr = get_global_ledger_manager()
        types = mgr.get_distinct_types()
    except Exception:
        types = []
    predefined = {
        "promise_broken": "答应没做到",
        "hidden_truth": "隐瞒被识破",
        "serious_flirt": "正经场合撩",
        "wander_check": "漫游行为核查"
    }
    parts = []
    for t in types:
        if t in predefined:
            parts.append(f"{t}({predefined[t]})")
        else:
            parts.append(t)
    if not parts:
        return "promise_broken(答应没做到)、hidden_truth(隐瞒被识破)、serious_flirt(正经场合撩)"
    return "、".join(parts)


def register_all_tools(
    glm_api_key: str = "",
    glm_api_url: str = "",
    glm_model: str = "glm-4v-flash",
    chrome_user_data: str = None,
    camera_device_name: str = "TIGA Device",
    include_agent_tools: bool = True
) -> Dict[str, BaseTool]:
    """
    注册所有可用工具

    Args:
        glm_api_key: GLM API密钥（保留兼容，视觉工具现用 call_vision_api 统一入口）
        glm_api_url: GLM API地址
        glm_model: GLM模型名称
        chrome_user_data: Chrome用户数据目录
        camera_device_name: 摄像头设备名称
        include_agent_tools: 是否包含 agent_tools_lib 的原生工具

    Returns:
        工具名称到工具实例的映射
    """
    tools = {}

    # ============ 自定义工具 ============

    # get_weather 已移除——天气由 Sentinel WeatherSource 自动注入上下文，
    # AI 每轮对话/哨兵/漫想都已含今日天气，无需 LLM 手动调用工具查询

    # check_phone 截屏工具和 Eyes 摄像头工具（统一视觉入口，无需传 API key）
    if glm_api_key:
        tools["take_screenshot"] = ScreenshotTool()
        # 电脑截屏是独立感官；check_phone 的手机截屏走 mobile relay，不调用它。

        # 摄像头工具
        tools["capture_camera"] = CameraTool(device_name=camera_device_name)
        tools["capture_camera"].visible_to_pro = False  # eyes 内部调用，不直接暴露

        # 👁️ Eyes — 视觉感官（融合手机/PC摄像头，对内调用上述工具）
        from .sensory_eyes import EyesTool
        tools["eyes"] = EyesTool(
            camera_tool=tools["capture_camera"],
        )

        # 📱 AI查手机 — 设备感知层（手机电量+屏幕时间+截屏）
        # mobile_relay 在 inject_eyes_dependencies() 中注入（与 Eyes 共用同一个 relay）
        from .check_phone import CheckPhoneTool
        tools["check_phone"] = CheckPhoneTool(
            mobile_relay=None,
            camera_tool=tools["capture_camera"],
            screenshot_tool=tools.get("take_screenshot"),
        )

    # 旧 XXD 档位入口已退役；不再注册到可执行工具目录。

    # 定时任务工具（无需配置）
    tools["create_scheduled_task"] = CreateScheduledTaskTool()
    tools["manage_scheduled_task"] = ManageScheduledTaskTool()
    tools["schedule_self_task"] = ScheduleSelfTaskTool()
    from .checkup_tools import CheckupNowTool, ScheduleCheckupTool
    tools['checkup_now'] = CheckupNowTool()
    tools['schedule_checkup'] = ScheduleCheckupTool()

    # 日历工具（无需配置）
    tools["manage_calendar"] = ManageCalendarTool()

    # 华为手环心率工具（无需配置）
    tools["band"] = BandTool()
    from .band_touch_tool import BandTouchTool
    tools['band_touch'] = BandTouchTool()

    # 记账本工具（无需配置）
    tools["manage_ledger"] = ManageLedgerTool()

    # 书柜工具（K 主动翻看生活档案，只读查询）
    tools["bookshelf"] = BookshelfTool()
    tools["deep_recall"] = DeepRecallTool()

    # 书柜参考书（主动随机查询/组合；结果走普通工具上下文，不维持隐藏注入状态）
    tools["book_choices"] = BookChoicesTool()

    # 历史原文追溯（只读取已锚定的 scene，不混入当前对话）
    tools["fetch_source_details"] = SourceTraceTool()

    # 开放线索（K 当前主动保留的未闭合关注）
    tools["keep_in_mind"] = KeepInMindTool()
    tools.update(register_rift_archive_tools())

    # AI 的私有朋友圈：一次性、UI-only，真实读写由独立 social_feed store
    # 负责；运行时依赖在 main 启动完成后通过 inject_social_feed_dependencies
    # 注入，避免工具目录反向导入 main。
    tools["manage_social_feed"] = ManageSocialFeedTool()


    from xhs_actions.chat import Xiaohongshu
    tools[Xiaohongshu.name] = Xiaohongshu()


    # 网易云音乐控制工具（无需配置，依赖 pyautogui + win32gui）
    tools["cloud_music"] = CloudMusicTool()

    # AI 语音消息工具 — TTS + RVC → AI 用自己声音说话
    tools["send_voice"] = SendVoiceTool()
    tools["craft_html"] = CraftHtmlTool()
    # 图片是异步 UI 附件：只保留 AI 的画面意图，不回注图片给模型。

    # 购物外包域工具：只暴露结构化需求/提案/确认/状态/取消五个名称；
    # 设备点击与真实提交能力留在域 MCP，当前默认 capability-disabled。
    try:
        from commerce_tool_adapter import register_commerce_tools
        tools.update(register_commerce_tools())
    except Exception as exc:
        print(f"购物工具注册失败: {type(exc).__name__}")

    # ============ 手机端远程工具（通过 WebSocket 在手机执行） ============
    # mobile_active_duration 已降级为内部工具（哨兵 current_app / ScreenTimeSource 已覆盖）
    # mobile_steps_sensor / mobile_heart_rate 已降级为内部工具（哨兵 StepCountSource / _mobile_hr_loop 已覆盖）

    tools["mobile_notifications"] = MobileRemoteTool()
    tools["mobile_notifications"].name = "mobile_notifications"
    tools["mobile_notifications"].single_use = True
    tools["mobile_notifications"].visible_to_pro = False  # 2026-08-23：内部工具——只供 NotificationsSource 数据源 + check_phone 附带读取，AI 不主动调用
    tools["mobile_notifications"].description = (
        "读取手机通知栏的最近消息。返回最近的通知标题和内容摘要。"
        "用于了解用户收到了什么消息、谁发来的。"
    )
    tools["mobile_notifications"].flash_description = "读手机通知栏最近消息"
    tools["mobile_notifications"].parameters_schema = {
        "type": "object", "properties": {}, "required": []
    }

    tools["mobile_screenshot"] = MobileRemoteTool()
    tools["mobile_screenshot"].name = "mobile_screenshot"
    tools["mobile_screenshot"].single_use = True
    tools["mobile_screenshot"].visible_to_pro = False  # check_phone 内部 relay
    tools["mobile_screenshot"].description = (
        "截取手机屏幕截图，返回 base64 编码的图片。"
        "用于观察用户正在看什么内容。"
    )
    tools["mobile_screenshot"].parameters_schema = {
        "type": "object", "properties": {}, "required": []
    }

    tools["mobile_camera"] = MobileRemoteTool()
    tools["mobile_camera"].name = "mobile_camera"
    tools["mobile_camera"].single_use = True
    tools["mobile_camera"].visible_to_pro = False  # eyes 内部 relay
    tools["mobile_camera"].description = (
        "用手机摄像头拍照，返回 base64 编码的图片。"
        "用于观察用户周围环境。"
    )
    tools["mobile_camera"].parameters_schema = {
        "type": "object", "properties": {
            "facing": {
                "type": "string",
                "enum": ["front", "back"],
                "description": "前置或后置摄像头，默认后置"
            }
        }, "required": []
    }

    # ============ agent_tools_lib 原生工具 ============

    if include_agent_tools:
        agent_tools = register_agent_tools()
        tools.update(agent_tools)

    return tools


def inject_social_feed_dependencies(
    tools: Dict[str, BaseTool],
    *,
    call_llm_func: Optional[Callable] = None,
    store: Any = None,
    on_notification: Optional[Callable] = None,
    run_visit: Optional[Callable] = None,
) -> None:
    """Inject runtime-only dependencies into the registered feed tool."""
    tool = (tools or {}).get("manage_social_feed")
    if tool is not None and hasattr(tool, "set_dependencies"):
        tool.set_dependencies(
            call_llm_func=call_llm_func,
            store=store,
            on_notification=on_notification,
            run_visit=run_visit,
        )


def get_visible_tool_capabilities(
    *,
    glm_api_key: Optional[str] = None,
    include_agent_tools: bool = True,
) -> list[dict[str, Any]]:
    """Return the current Pro-visible tool facts without executing anything.

    The brain-document generator must not construct a second, hand-maintained
    tool list.  The normal registration function is therefore used as the
    authority, but only its metadata is read here.  Constructors in this
    registry are deliberately lazy with respect to cameras, Bluetooth,
    network calls and device actions; none of those actions happen until
    ``BaseTool.execute`` is called.

    ``glm_api_key`` is only a registration feature flag.  Its value is never
    returned.  When omitted, the already-loaded process environment decides
    whether the visual tools are part of the real registry.
    """

    import os

    registration_key = glm_api_key
    if registration_key is None:
        registration_key = os.getenv("GLM_API_KEY", "")

    try:
        registered = register_all_tools(
            glm_api_key=registration_key,
            include_agent_tools=include_agent_tools,
        )
    except Exception:
        # A missing optional dependency must not make self-reflection claim
        # that no capabilities exist.  The normal registry may still be
        # queried in a fully configured process; this path is a safe empty
        # snapshot for the documentation helper.
        return []

    capabilities: list[dict[str, Any]] = []
    for name, tool in registered.items():
        if not getattr(tool, "visible_to_pro", True):
            continue
        description = (
            getattr(tool, "flash_description", "")
            or getattr(tool, "description", "")
            or "已注册行动能力"
        )
        capabilities.append(
            {
                "name": str(name),
                "description": " ".join(str(description).split())[:180],
                "source": "behavior_scheduler registration",
                "freshness": "current registration",
            }
        )
    return capabilities


# 手机 Relay 的协议名称清单，仅供兼容性诊断脚本检查；它不是 AI 的工具注册表。
# 实际执行入口由各领域工具直接发送对应 relay 名称。
MOBILE_REMOTE_TOOLS = {
    "mobile_camera", "mobile_screenshot",
    "mobile_active_duration", "mobile_notifications",
    "mobile_steps_sensor", "mobile_location",
    "mobile_battery", "mobile_usage", "mobile_notify",
    "mobile_wifi_status",
    "mobile_sensor_context",  # 2026-08-24：手机姿态/运动/光线（AionsHome 移植）
    "mobile_foreground_app",  # 内部：哨兵手机前台检测
}

def set_mobile_relay_callback(cb: Optional[Callable]):
    """Compatibility setter; shared_state owns the single current callback."""
    from shared_state import set_mobile_relay_callback as _set_shared
    _set_shared(cb)


async def push_mobile_notification(title: str, body: str, *, assistant_body: bool = False) -> bool:
    """自动推送通知到人类伙伴手机；先入队，失败保留待投递状态。

    Args:
        title: 通知标题
        body: 通知内容（会自动截断到120字符）
        assistant_body: AI 的自然语言正文；入队、截短前共用正文清洗

    Returns:
        True 如果推送成功，False 如果手机未连接或推送失败
    """
    if assistant_body:
        from visible_reply import clean_visible_reply
        body = clean_visible_reply(body)
        if not body.strip():
            return False
    import asyncio as _asyncio_mobile_push
    import logging as _logging_mobile_push
    _logger_mpn = _logging_mobile_push.getLogger(__name__)
    import uuid as _uuid_mobile_push
    from mobile_relay.delivery import enqueue as _enqueue_delivery
    delivery_id = _enqueue_delivery(title, body)
    relay = get_mobile_relay_callback()
    if relay is None:
        _logger_mpn.debug("push_mobile_notification: 无 mobile relay callback，已进入待投递队列")
        return False
    try:
        from mobile_relay.delivery import mark_delivered as _mark_delivered
        from mobile_relay.delivery import mark_failed as _mark_failed
        truncated_body = body[:120] + ("…" if len(body) > 120 else "")
        result = await _asyncio_mobile_push.wait_for(
            relay(
                str(_uuid_mobile_push.uuid4()), "mobile_notify",
                {"title": title, "body": truncated_body, "delivery_id": delivery_id}
            ),
            timeout=15.0
        )
        ok = result.get("success") is True if isinstance(result, dict) else False
        if ok:
            _mark_delivered(delivery_id)
        else:
            _mark_failed(delivery_id, "relay_rejected")
        return ok
    except Exception as e:
        try:
            from mobile_relay.delivery import mark_failed as _mark_failed
            _mark_failed(delivery_id, type(e).__name__)
        except Exception:
            pass
        _logger_mpn.warning(f"push_mobile_notification 失败 (title={title}): {e}")
        return False


def inject_eyes_dependencies(
    tools: Dict[str, BaseTool],
    flash_llm_func=None,
    mobile_relay=None,
):
    """向 EyesTool 注入运行时依赖（由 BehaviorScheduler 在初始化时调用）"""
    eyes = tools.get("eyes")
    if eyes and hasattr(eyes, '_flash_llm'):
        eyes._flash_llm = flash_llm_func
        eyes._mobile_relay = mobile_relay
        # 同时注入 get_tools 以便动态获取最新工具实例
        eyes._get_tools = lambda: tools

    # 同时注入 check_phone
    phone = tools.get("check_phone")
    if phone and hasattr(phone, '_mobile_relay'):
        phone._mobile_relay = mobile_relay
        phone._get_tools = lambda: tools


class MobileRemoteTool(BaseTool):
    """通过 WebSocket 在手机端远程执行的工具基类。

    不本地执行，而是将请求通过 WebSocket 发送到手机，
    手机 Capacitor 插件执行后将结果回传。
    """
    name: str = ""
    description: str = ""
    parameters_schema: Dict[str, Any] = {}

    async def execute(self, **kwargs) -> ToolResult:
        relay = get_mobile_relay_callback()
        if relay is None:
            return ToolResult(
                status=ToolStatus.ERROR,
                content="",
                error="手机未连接（Tailscale 可能断开）"
            )
        request_id = str(_uuid.uuid4())
        try:
            result_data = await relay(request_id, self.name, kwargs)
            if not isinstance(result_data, dict):
                return ToolResult(
                    status=ToolStatus.ERROR, content="", error="手机执行结果未确认",
                    extra_data={"execution_status": "unknown"},
                )
            success = result_data.get("success") is True
            unknown = (result_data.get("execution_status") == "unknown"
                       or not isinstance(result_data.get("success"), bool))
            # Copy the native receipt: projecting a tool result must not mutate it.
            extra = dict(result_data.get("extra_data") or {})
            if unknown:
                success = False
                extra["execution_status"] = "unknown"
            if result_data.get("image_base64"):
                extra["image_base64"] = result_data["image_base64"]
            if result_data.get("data"):
                extra["data"] = result_data["data"]
            return ToolResult(
                status=(ToolStatus.SUCCESS if success else
                        ToolStatus.ERROR if unknown else ToolStatus.FAILED),
                content=result_data.get("content", ""),
                error=None if success else (result_data.get("error")
                    or result_data.get("content")
                    or ("手机执行结果未确认" if unknown else "手机端执行失败")),
                extra_data=extra if extra else None,
            )
        except Exception as e:
            return ToolResult(
                status=ToolStatus.ERROR,
                content=str(e),  # 保留完整诊断信息，供上层日志和前端展示
                error=str(e),
            )


def get_tools_description(tools: Dict[str, BaseTool]) -> str:
    from .tool_guidance import build_stable_tool_guidance
    return build_stable_tool_guidance(tools)
