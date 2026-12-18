"""Local identity material for the existing private-chat fallback paths."""
import logging

from cognition.books import core_context
from cognition.other_legacy import core_context as other_core_context
from .assembly import assemble_messages

logger = logging.getLogger(__name__)


def core_prefix(persona: str) -> str:
    """Keep the same core authority when retrieval or Builder is unavailable.

    This does not recover missing retrieval results or retry the scheduler.
    Both readers are local, source-aware projections used by FULL_CHAT.
    """
    parts = [str(persona or '')]
    for label, reader in (('主体与核心自我', core_context),
                          ('他者书核心与关系', other_core_context)):
        try:
            text = reader(interlocutor_ids=['human'])
        except (OSError, ValueError, TypeError):
            logger.warning('Private-chat fallback source unavailable: %s', label)
            text = '本轮未能读取这部分来源。'
        if text:
            parts.append(f'【{label}】\n{text}')
    return '\n\n'.join(part for part in parts if part)


def with_core(messages, *, persona=''):
    """Own the message copies and change only their first identity prefix."""
    result = assemble_messages(history=messages)
    if result and result[0].get('role') == 'system':
        result[0]['content'] = core_prefix(result[0].get('content') or persona)
    else:
        result.insert(0, {'role': 'system', 'content': core_prefix(persona)})
    return result
