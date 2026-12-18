"""Sleep intent is immediate; closing the active day can happen later."""


def set_covenant_status(status: str, source: str) -> None:
    from wander_manager.user_status import UserStatus, get_user_status
    from wander_manager.manager import get_wander_manager

    # Cancelling an old countdown must not overwrite a subsequent manual state.
    if status == "idle" and get_user_status() != UserStatus.SLEEPING:
        return
    get_wander_manager().set_user_status(status, "", source=source)
