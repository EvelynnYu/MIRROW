"""Compile AI's authored actions against the registry available at this entry."""
from collections import Counter, defaultdict
from datetime import datetime
from typing import Any

from context_scheduler_log import write_log as _log_context_scheduler
from tool_action_protocol import resolve_tool_name


async def compile_action_batch(directives, tools, *, extract=None):
    """Keep tool choice and order. Compile literal fields locally and batch the rest."""
    slots = []
    unresolved = []
    routes = []
    for directive in directives:
        name = resolve_tool_name(str(directive.get("tool") or ""), tools)
        if not name or not getattr(tools[name], "visible_to_pro", True):
            continue
        tool = tools[name]
        instruction = str(directive.get("instruction") or "").strip()
        literal = getattr(tool, "compile_action_text", None)
        params = literal(instruction) if callable(literal) else None
        route = "工具直读"
        if params is None:
            route = "本地字段"
            schema = getattr(tool, "parameters_schema", None) or getattr(tool, "input_schema", None) or {}
            fields = schema.get("properties", {})
            if not instruction or not fields:
                params = {}
            elif len(fields) == 1:
                field, definition = next(iter(fields.items()))
                if definition.get("type") == "string" and not definition.get("enum"):
                    params = {field: instruction}
        if params is None:
            route = "交给Flash"
            unresolved.append((len(slots), {"tool": name, "instruction": instruction}))
        slots.append({"tool": name, "parameters": params})
        routes.append(f"{name}={route}")
    if routes:
        _log_context_scheduler("工具参数解析路径 | " + ", ".join(routes))
    if not unresolved:
        return slots

    actions = [action for _, action in unresolved]
    compile_error = ""
    try:
        result = await extract_action_parameters(actions, tools) if extract is None else await extract(actions)
    except Exception as exc:
        _log_context_scheduler(f"自然语言动作参数编译失败: {type(exc).__name__}")
        compile_error = f"动作参数编译失败（{type(exc).__name__}）"
        for index, _ in unresolved:
            slots[index]["_compile_error"] = compile_error
        return slots
    if isinstance(result, dict):
        compile_error = str(result.get("_compile_error") or "").strip()
        calls = result.get("tool_calls") or result.get("tool_call") or (
            [result] if (result.get("tool") or result.get("name")) else []
        )
    else:
        calls = result
    if isinstance(calls, dict):
        calls = [calls]
    if not isinstance(calls, list):
        reason = compile_error or "动作参数编译失败（编译器返回格式无效）"
        for index, _ in unresolved:
            slots[index]["_compile_error"] = reason
        return slots
    param_keys = ("parameters", "arguments", "params", "args", "input_schema")
    by_tool = defaultdict(list)
    for call in calls:
        if isinstance(call, dict):
            name = resolve_tool_name(str(call.get("tool") or call.get("name") or ""), tools)
            if name and any(key in call and call[key] is not None for key in param_keys):
                by_tool[name].append(dict(call, tool=name))
    # Missing or extra instances cannot be assigned to repeated actions reliably.
    # Single-action calls may legitimately compile into multiple calls (e.g., settling two ledger items).
    counts = Counter(action["tool"] for action in actions)
    mismatch_errors = {}
    for name in counts:
        if counts[name] > 1 and len(by_tool[name]) != counts[name]:
            by_tool[name].clear()
            mismatch_errors[name] = "动作参数编译失败（同工具多条指令数量不匹配）"
    unresolved_map = {index: action for index, action in unresolved}
    expanded_slots = []
    for index, slot in enumerate(slots):
        action = unresolved_map.get(index)
        if action is None:
            expanded_slots.append(slot)
            continue
        name = action["tool"]
        candidates = by_tool[name]
        if candidates:
            if counts[name] == 1:
                expanded_slots.extend(candidates)
                by_tool[name] = []
            else:
                expanded_slots.append(candidates.pop(0))
        else:
            slot["_compile_error"] = (
                mismatch_errors.get(name)
                or compile_error
                or "动作参数编译失败（编译器未返回有效参数）"
            )
            expanded_slots.append(slot)
    return expanded_slots


async def extract_action_parameters(actions, tools):
    contracts: dict[str, Any] = {}
    for action in actions:
        name = str(action.get("tool") or "")
        tool = tools.get(name)
        if not tool:
            continue
        schema = getattr(tool, "parameters_schema", None) or getattr(tool, "input_schema", None) or {}
        contracts[name] = {
            "description": (getattr(tool, "flash_description", "") or getattr(tool, "description", ""))[:240],
            "schema": schema,
        }
    now_str = datetime.now().strftime("%Y-%m-%dT%H:%M:%S")
    from .tool_compiler_prompt import action_compiler_prompt
    prompt = action_compiler_prompt(contracts, actions, now_str)
    try:
        from neuron_registry import neuron_trace
        from wander_manager.flash_structured import call_flash_json_detailed
        with neuron_trace("tool_action_compiler", model="Flash") as trace:
            trace.set_input(prompt)
            response = await call_flash_json_detailed(
                [{"role": "user", "content": prompt}],
                temperature=0.0,
                max_tokens=4096,
                json_mode=True,
                enable_thinking=False,
                route_label="behavior_tool_compiler",
            )
            content = response.raw_content or ""
            trace.set_output(content[:300])
        if response.status != "ok" or not isinstance(response.parsed, dict):
            _log_context_scheduler(
                f"自然语言动作参数编译失败: {response.status}/{response.error}"
            )
            detail = f"{response.status}:{response.error}" if response.error else (response.status or "error")
            return {"tool_calls": None, "_compile_error": f"动作参数编译失败（{detail}）"}
        parsed = response.parsed
        has_calls = bool(
            parsed.get("tool_calls")
            or parsed.get("tool_call")
            or (parsed.get("tool") or parsed.get("name"))
        )
        if not has_calls:
            _log_context_scheduler("自然语言动作参数编译未返回调用")
            return {"tool_calls": None, "_compile_error": "动作参数编译失败（编译器未返回调用）"}
        return parsed
    except Exception as exc:
        _log_context_scheduler(
            f"自然语言动作参数编译失败: {type(exc).__name__}: {str(exc)[:120]}"
        )
        return {"tool_calls": None, "_compile_error": f"动作参数编译失败（{type(exc).__name__}）"}
