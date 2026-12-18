"""First publication time shared by live NL and its durable chat row."""
from contextvars import ContextVar

from time_utils import now_iso


message_clock = ContextVar("scheduler_message_clock", default=None)


def stamp_reply(data):
    """A repeated publication keeps the same time; IDs are not timestamps."""
    times = message_clock.get()
    message_id = data.get("message_id")
    timestamp = (times or {}).get(message_id) or data.get("timestamp") or now_iso()
    if times is not None and message_id:
        times.setdefault(message_id, timestamp)
    data["timestamp"] = timestamp


def message_time_snapshot():
    return dict(message_clock.get() or {})
