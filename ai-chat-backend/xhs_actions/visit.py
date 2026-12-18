"""Restore the verified recommendation tab after the outermost phone visit."""
from contextlib import asynccontextmanager
from contextvars import ContextVar
import logging

from android_device_gateway.gateway import DeviceBusyError

logger = logging.getLogger(__name__)
_visit = ContextVar('xhs_phone_visit', default=None)
_last_launch = None


def opened(source, serial):
    """Called under the phone lease, after a successful XHS launch."""
    global _last_launch
    token = _last_launch = object()
    visit = _visit.get()
    if visit is not None:
        visit['launch'] = (token, source, serial)


def remember_verified_post(account_id: str, locator: dict) -> None:
    """Record the currently open verified post within an active phone_visit."""
    visit = _visit.get()
    if visit is None or not account_id or not isinstance(locator, dict):
        return
    visit['verified_post'] = {
        'account_id': account_id,
        'profile_id': locator.get('profile_id', ''),
        'note_title': locator.get('note_title', ''),
        'note_author': locator.get('note_author', ''),
        'note_body': locator.get('note_body', ''),
    }


def is_verified_post_in_visit(account_id: str, locator: dict) -> bool:
    """Return True if the same verified account+locator was already opened in this visit."""
    visit = _visit.get()
    if visit is None or not account_id or not isinstance(locator, dict):
        return False
    saved = visit.get('verified_post')
    if not isinstance(saved, dict) or saved.get('account_id') != account_id:
        return False
    if not saved.get('profile_id') or saved.get('profile_id') != locator.get('profile_id'):
        return False
    from xhs_interactions.post_identity import matches_locator
    return matches_locator(saved, locator)


async def return_home(source, serial):
    from wander_manager.xhs_profile_navigation import ProfileNavigator
    from wander_manager.xhs_feed_navigation import enter_recommend
    page = await ProfileNavigator(source, serial).snapshot()
    await enter_recommend(source, serial, page)


@asynccontextmanager
async def phone_visit():
    if _visit.get() is not None:
        yield
        return
    visit = {}
    scope = _visit.set(visit)
    try:
        yield
    finally:
        _visit.reset(scope)
        if visit.get('launch'):
            token, source, serial = visit['launch']
            try:
                with await source.lease_manager.acquire_async('xhs_return_home', timeout=0):
                    if token is _last_launch:
                        await return_home(source, serial)
            except DeviceBusyError:
                logger.debug('小红书收尾时手机已被占用。')
            except ValueError as exc:
                reason = '保留当前编辑页' if str(exc) == 'existing_editor_requires_attention' else '首页尚未核验'
                logger.info('小红书收尾：%s。', reason)
            except Exception as exc:
                logger.warning('小红书首页收尾未完成 (%s)', type(exc).__name__)
