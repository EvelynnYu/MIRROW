"""Request-local phase timings for the existing chat assembly deadline."""
import asyncio
from contextvars import ContextVar
from dataclasses import dataclass, field
import logging
from time import monotonic


@dataclass
class _Progress:
    stage: str = "schedule"
    started: float = field(default_factory=monotonic)
    completed: list = field(default_factory=list)


_progress = ContextVar("chat_context_progress", default=None)
logger = logging.getLogger(__name__)


def mark_stage(stage):
    progress = _progress.get()
    if progress is not None:
        now = monotonic()
        progress.completed.append((progress.stage, round((now - progress.started) * 1000)))
        progress.stage = stage
        progress.started = now


async def wait_for_chat_context(build, *, timeout):
    progress = _Progress()
    token = _progress.set(progress)
    try:
        return await asyncio.wait_for(build, timeout=timeout)
    except asyncio.TimeoutError:
        logger.warning("Chat context timeout: current=%s current_ms=%d prior_stages_ms=%s",
                       progress.stage, round((monotonic() - progress.started) * 1000),
                       progress.completed)
        raise
    finally:
        _progress.reset(token)
