"""Tools the auxiliary intent recognizer may infer from conversation."""

# Main-model registration and Flash recovery are independent permissions.
# New tools become eligible for recovery only when explicitly listed here.
RECOVERABLE_TOOLS = frozenset({
    "eyes", "check_phone", "take_screenshot", "band", "band_touch",
    "create_scheduled_task", "manage_scheduled_task", "schedule_self_task",
    "checkup_now", "schedule_checkup", "manage_calendar", "manage_ledger",
    "bookshelf", "deep_recall", "fetch_source_details", "keep_in_mind",
    "book_choices",
    "manage_social_feed", "cloud_music",
    "send_voice", "web_search",
})


def can_recover(name, registry, parameters=None):
    if name not in RECOVERABLE_TOOLS or name not in registry or not getattr(registry[name], "visible_to_pro", True):
        return False
    if name == "schedule_self_task" and isinstance(parameters, dict) and parameters.get("tool_name"):
        # The scheduled executor may fuzzy-match a different name later.
        # Only an exact, eligible pre-execution target can be delegated here.
        target = parameters["tool_name"]
        return isinstance(target, str) and can_recover(target, registry, parameters.get("tool_params"))
    return True
