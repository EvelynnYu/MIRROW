"""Complete only the accepted voice source; no full-session replacement."""
import json


async def apply_result(record):
    from event_chronicle import get_global_chronicle
    from session_manager import get_global_session_manager
    binding = record['binding']
    sid, mid = binding['session_id'], binding['message_id']
    chronicle = get_global_chronicle()
    updated = chronicle.complete_voice_transcription(
        sid, mid, record['id'], binding['content'], record['text'], record['status'])
    if not updated:
        return False
    attachment = json.loads(updated['voice_attachment'])
    manager = get_global_session_manager()
    if not manager or not await manager.complete_voice_transcription(
            sid, mid, record['id'], binding['content'], updated['content'], attachment):
        raise RuntimeError('voice_transcription_cache_sync_pending')
    if record['text']:
        from message_mutation_effects import _reconcile_memory_v2_sources
        _reconcile_memory_v2_sources([mid], mutation='edit', revision_material=updated['content'],
                                    refresh_read_model=False)
        from affect import get_affect_service
        service = get_affect_service()
        existing = service.store.get_source_revision('conversation_message', mid)
        if not existing:
            service.observe_user_message(content=updated['content'], source_id=mid, session_id=sid,
                                         occurred_at=updated['timestamp'], trace_id=service.trace_id())
        else:
            service.edit_source(source_id=mid, new_content=updated['content'],
                                session_id=sid, role='user', occurred_at=updated['timestamp'])
    return True
