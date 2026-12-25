"""Category inheritance and Beijing schedules, independent of prompt recipes.

An absent category policy preserves the old family/node chains. Merely opening
settings never migrates effective routing or writes credentials.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field, field_validator

INTELLIGENCE_TIERS = {
    "dayend_deep": "深度日结与认知",
    "memory_coding": "记忆编码与摘要",
    "utility_fast": "轻量结构化与工具",
}
TIER_DESCRIPTIONS = {
    "dayend_deep": "三书认知消化、日记／日总结、认知简版复核、习惯提取与证据审核、事件续接复审（高智低频，约 10 次/天）",
    "memory_coding": "正式记忆分盒、半日摘要、周期周/月报（中智高频，约 50 次/天）",
    "utility_fast": "意图分析、工具编译、设备活动摘要、环境聆听、习惯初筛与外设参数（低智高频）",
}
LEGACY_CATEGORIES = {"high": "高缓存命中率", "low": "低缓存命中率"}
CATEGORIES = {**INTELLIGENCE_TIERS, **LEGACY_CATEGORIES}
DAYEND_DEEP_ROUTES = frozenset({
    "daily_summary",
    "cognition_maintenance",
    "cognition_brief_review",
    "cognition_habit_extract",
    "cognition_habit_claim_review",
    "memory_continuation_review",
    "memory_continuation_review_backup",
})
MEMORY_CODING_ROUTES = frozenset({
    "memory_encoding",
})
BEIJING = timezone(timedelta(hours=8))
EXPRESSION_ROUTES = {"wander_message", "sentinel_push", "workshop_expression", "workshop_k_visit", "wander_xhs_publication", "wander_xhs_interactions"}


class TimeWindow(BaseModel):
    model_config = ConfigDict(extra="forbid")
    start: str = Field(pattern=r"^(?:[01][0-9]|2[0-3]):[0-5][0-9]$")
    end: str = Field(pattern=r"^(?:[01][0-9]|2[0-3]):[0-5][0-9]$")

    def contains(self, now: datetime) -> bool:
        value = now.strftime("%H:%M")
        return self.start <= value < self.end if self.start < self.end else value >= self.start or value < self.end


class CategoryPolicy(BaseModel):
    model_config = ConfigDict(extra="forbid")
    inherit_from: Literal["main", "dayend_deep", "memory_coding", "utility_fast"] | None = None
    peak_enabled: bool = False
    constant: list[str] = Field(default_factory=list, max_length=32)
    peak: list[str] = Field(default_factory=list, max_length=32)
    valley: list[str] | None = Field(default=None, max_length=32)
    schedule: Literal["official", "custom"] = "official"
    windows: list[TimeWindow] = Field(default_factory=lambda: [TimeWindow(start="09:00", end="12:00"), TimeWindow(start="14:00", end="18:00")], max_length=12)
    weekdays: list[int] = Field(default_factory=lambda: [0, 1, 2, 3, 4], max_length=7)
    holiday_dates: list[str] = Field(default_factory=list, max_length=370)
    retry_rounds: int = Field(default=3, ge=1, le=3)
    retry_delay_seconds: int = Field(default=10, ge=1, le=300)
    expiry_seconds: int = Field(default=3600, ge=30, le=86400)

    @field_validator("weekdays")
    @classmethod
    def valid_weekdays(cls, values):
        if len(set(values)) != len(values) or any(n not in range(7) for n in values):
            raise ValueError("无效星期配置")
        return values

    @field_validator("holiday_dates")
    @classmethod
    def valid_holidays(cls, values):
        from datetime import date
        for value in values:
            date.fromisoformat(value)
        return values


def route_role(route: str) -> str:
    return "expression" if route in EXPRESSION_ROUTES else "internal"


def supported_roles(model: dict) -> set[str]:
    explicit = model.get("roles")
    name = str(model.get("model", "")).casefold()
    roles = {"internal"}
    if model.get("profile") == "gemini" and "gemini" in name and "expression" in (explicit or []):
        roles.add("expression")
    if "deepseek" in name:
        if "pro" in name:
            roles.add("main")
            # Pro can speak externally when explicitly enabled for expression.
            if "expression" in (explicit or []):
                roles.add("expression")
        if "flash" in name:
            roles.add("expression")
    return roles & set(explicit) if explicit else roles


def tier_for(route: str) -> str:
    if route in DAYEND_DEEP_ROUTES:
        return "dayend_deep"
    if route in MEMORY_CODING_ROUTES:
        return "memory_coding"
    return "utility_fast"


def category_for(route: str, assignments: dict | None = None, policies: dict | None = None) -> str:
    from .catalog import group_for
    family = group_for(route)
    using_tiers = bool(policies and any(key in INTELLIGENCE_TIERS for key in policies))
    if assignments and (route in assignments or family in assignments):
        assigned = assignments.get(route, assignments.get(family))
        valid_target = INTELLIGENCE_TIERS if using_tiers else LEGACY_CATEGORIES
        if assigned in valid_target:
            return assigned
    if using_tiers:
        return tier_for(route)
    if route in EXPRESSION_ROUTES or family in {"sentinel", "wander_activity"}:
        return "high"
    return "low"


def period_for(policy: CategoryPolicy, now: datetime | None = None) -> str:
    now = now or datetime.now(BEIJING)
    now = now.replace(tzinfo=BEIJING) if now.tzinfo is None else now.astimezone(BEIJING)
    if not policy.peak_enabled:
        return "constant"
    if policy.schedule == "official":
        from deepseek_tariff import is_peak, HOLIDAYS
        if now.year not in HOLIDAYS:
            return "constant"
        peak = is_peak(now.isoformat())
        # Unknown calendar years retain the constant route rather than silently
        # promising an official valley discount.
        return "constant" if peak is None else "peak" if peak else "valley"
    # For windows crossing midnight, the early segment belongs to the previous
    # start day; a Friday night remains active early Saturday.
    for window in policy.windows:
        if window.start == window.end:
            continue
        start_day = now.date()
        if window.start > window.end and now.strftime("%H:%M") < window.end:
            start_day -= timedelta(days=1)
        if start_day.weekday() in policy.weekdays and start_day.isoformat() not in policy.holiday_dates and window.contains(now):
            return "peak"
    return "valley"


def _select_policy_chain(config, category: str, now: datetime | None = None,
                         _visited: set[str] | None = None) -> tuple[list[str], dict]:
    visited = set(_visited or ())
    if category in visited:
        return [], {"category": category, "period": "cycle", "inherited": True}
    visited.add(category)
    policy = config.policies.get(category)
    if policy is None and category in INTELLIGENCE_TIERS:
        for fallback_key in ("memory_coding", "utility_fast", "dayend_deep", "low"):
            if fallback_key in config.policies:
                policy = config.policies[fallback_key]
                break
    if policy is None:
        return [], {"category": category, "period": "unconfigured", "inherited": False}
    if policy.inherit_from == "main":
        return [], {"category": category, "period": "inherit_main", "inherited": True, "inherit_from": "main"}
    if policy.inherit_from:
        target_chain, target_meta = _select_policy_chain(config, policy.inherit_from, now, visited)
        return target_chain, {**target_meta, "category": category, "inherit_from": policy.inherit_from, "inherited": True}
    period = period_for(policy, now)
    chain = policy.constant if period == "constant" else policy.peak if period == "peak" else policy.constant if policy.valley is None else policy.valley
    return list(chain), {"category": category, "period": period, "inherited": True}


def select_ids(config, route: str, now: datetime | None = None) -> tuple[list[str], dict]:
    from .catalog import group_for
    family = group_for(route)
    category = category_for(route, config.assignments, config.policies)
    if route in config.overrides:
        return list(config.overrides[route]), {"category": category, "period": "override", "inherited": False}
    has_tiers = any(key in INTELLIGENCE_TIERS for key in config.policies)
    if category not in config.policies and not (category in INTELLIGENCE_TIERS and has_tiers):
        return list(config.chains.get(family, [])), {"category": category, "period": "legacy", "inherited": False}
    return _select_policy_chain(config, category, now)


def validate_policies(config, known: set[str]) -> None:
    from .catalog import GROUP_IDS, NODE_LABELS, RETIRED_WANDER_NODES
    if not set(config.policies) <= set(CATEGORIES):
        raise ValueError("未知任务大类")
    if not set(config.assignments) <= GROUP_IDS | NODE_LABELS.keys() | RETIRED_WANDER_NODES.keys():
        raise ValueError("未知分类节点")
    if any(value not in CATEGORIES for value in config.assignments.values()):
        raise ValueError("未知任务大类")
    for category, policy in config.policies.items():
        if policy.inherit_from:
            if category in LEGACY_CATEGORIES:
                raise ValueError("旧版大类不支持跨档位继承")
            if policy.inherit_from != "main":
                if policy.inherit_from not in config.policies:
                    raise ValueError("继承的目标档位尚未启用")
                seen = {category}
                cursor = policy.inherit_from
                while cursor and cursor != "main":
                    if cursor in seen:
                        raise ValueError("档位继承不能形成循环")
                    seen.add(cursor)
                    cursor = config.policies[cursor].inherit_from if cursor in config.policies else None
        needs_stable = category in LEGACY_CATEGORIES or "direct_flash" in (*policy.constant, *policy.peak, *(policy.valley or []))
        if needs_stable:
            stable = "direct_flash"
            stable_source = next(((s, m) for s in config.stations for m in s.models if m.id == stable), None)
            if not stable_source or not stable_source[0].enabled or not stable_source[1].enabled:
                raise ValueError("大类策略需要启用末尾官方稳定来源")
        for chain in [policy.constant, policy.peak, *([] if policy.valley is None else [policy.valley])]:
            if len(set(chain)) != len(chain) or not set(chain) <= known:
                raise ValueError("顺位包含重复或不存在的来源")
        if not policy.inherit_from and (
            not policy.constant or (policy.peak_enabled and not policy.peak) or (policy.peak_enabled and policy.valley == [])
        ):
            raise ValueError("生效策略必须配置完整的常驻及峰谷顺位")
        if any(w.start == w.end for w in policy.windows):
            raise ValueError("时段起止不能相同")


def public_categories(config) -> list[dict]:
    from .catalog import public_groups
    groups = public_groups()
    use_tiers = not config.policies or any(key in INTELLIGENCE_TIERS for key in config.policies)
    active = INTELLIGENCE_TIERS if use_tiers else LEGACY_CATEGORIES
    effective_policies = config.policies if any(key in INTELLIGENCE_TIERS for key in config.policies) else ({"dayend_deep": None} if use_tiers else None)
    return [{
        "id": key,
        "label": label,
        "description": TIER_DESCRIPTIONS.get(key, ""),
        "groups": [{**g, "nodes": nodes} for g in groups
                   if (nodes := [n for n in g["nodes"] if category_for(n["id"], config.assignments, effective_policies) == key])],
    } for key, label in active.items()]
