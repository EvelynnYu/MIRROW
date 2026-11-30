"""Same-call, source-bound behavior facets; independent of an event's lead actor."""
import hashlib

VERSION = 'behavior-evidence-v1'
FORMAL_VERSION = 'formal-box-behavior-v1'
SUFFIX = '+' + VERSION
# A batch which began before activation retains its paid/frozen identity.
START_SOURCE_AT = '2026-10-26T04:00:00+08:00'
STATUSES = ('occurred', 'planned', 'recollection', 'unknown')
BASES = ('intent', 'result', 'statement')


def enabled(version):
    return SUFFIX in version


GUIDANCE = (
    '\nEach episode also supplies behavior_evidence for human concrete behaviors supported '
    'by her own ordinary user messages, including her secondary behaviors in AI-led episodes. '
    'Other actors and execution receipts remain in the normal episode fields. Each '
    'item has its own subject_id, event_type, temporal_status, source_ref and exact contiguous quote. '
    'Use the full conversation to resolve who acted and whether the act occurred, is planned, '
    'is a recollection or remains unknown; the lead event actor/type/time does not decide this. '
    'human evidence cites her own ordinary user message; a request from AI or his retelling '
    'does not establish her action. Separate clauses about a completed act and a future plan '
    'have separate quotes and statuses, even in one message. Multiple reports of the same act '
    'remain evidence within one episode. An empty array is valid when no concrete behavior is supported. '
    'In source_notes, explicit identity/time corrections and later completion/cancellation '
    'of an earlier unmet state receive their own update. Preserve both the corrected fact '
    'and its actual timing, including short answers resolved from the preceding question.'
)


def schema_for(schema, version, messages=None):
    if not enabled(version):
        return schema
    episode = schema['properties']['episodes']['items']
    fields = {
        'subject_id': {'type': 'string', 'enum': ['human']},
        'event_type': dict(episode['properties']['event_type']),
        'temporal_status': {'type': 'string', 'enum': list(STATUSES)},
        'source_ref': {'type': 'string'},
        'quote': {'type': 'string', 'minLength': 1, 'maxLength': 600},
    }
    episode['properties']['behavior_evidence'] = {'type': 'array', 'maxItems': 32,
        'items': {'type': 'object', 'properties': fields, 'required': list(fields),
                  'additionalProperties': False}}
    if messages is not None:
        eligible = [f's{i + 1}' for i, message in enumerate(messages)
                    if message.role == 'user' and message.source_kind == 'chat' and not message.event_type]
        if eligible:
            fields['source_ref']['enum'] = eligible
        else:
            episode['properties']['behavior_evidence']['maxItems'] = 0
    if 'behavior_evidence' not in episode['required']:
        episode['required'].append('behavior_evidence')
    return schema


def parse(value, by_ref, episode_refs, participants, event_types, *, formal=False, excluded_receipts=None):
    if not isinstance(value, list) or len(value) > 32:
        raise ValueError('behavior_evidence_array')
    result = []
    for item in value:
        fields = {'subject_id', 'event_type', 'temporal_status', 'source_ref', 'quote'}
        if formal:
            fields.add('behavior')
            fields.add('state_basis')
        if (not isinstance(item, dict) or set(item) != fields
                or any(not isinstance(v, str) for v in item.values())):
            raise ValueError('behavior_evidence_fields')
        if formal:
            if item['state_basis'] not in BASES:
                raise ValueError('behavior_evidence_state_basis')
            if item['temporal_status'] == 'occurred' and item['state_basis'] != 'result':
                # Recorded, never rewritten: the basis often describes the
                # quoted content ("药吃了没") while the behavior itself really
                # happened ("催吃药"). Rewriting on that reading would delete
                # real occurrences, so the conflict stays visible instead.
                item = dict(item, state_basis_conflict=True)
        ref = item['source_ref']
        if ref not in episode_refs or ref not in by_ref:
            raise ValueError('behavior_evidence_source')
        message = by_ref[ref]
        subject = item['subject_id']
        if subject not in ({'human', 'k'} if formal else {'human'}) or subject not in participants:
            raise ValueError('behavior_evidence_subject')
        from .encoding import _is_k_action_source, _is_human_action_source
        speaker_ok = ({'k': _is_k_action_source, 'human': _is_human_action_source}[subject](message)
                      if formal else message.role == {'human': 'user', 'k': 'assistant'}[subject])
        # Recalling someone else's past act preserves the actual speaker and
        # quote; it never establishes a new occurrence in frequency counting.
        reported_recollection = (formal and item['temporal_status'] == 'recollection'
                                 and message.role in {'user', 'assistant'}
                                 and message.source_kind == 'chat' and not message.event_type)
        receipt_only = (not formal and excluded_receipts is not None and message.role == 'event'
                        and bool(message.event_type) and subject in message.action_actor_ids)
        if (not (speaker_ok or reported_recollection)
                or (subject == 'human' and not formal and (message.event_type or message.source_kind != 'chat'))
                or (not formal and (message.event_type or message.source_kind != 'chat'))):
            if not receipt_only:
                raise ValueError('behavior_evidence_speaker')
        if formal and (not item['behavior'].strip() or len(item['behavior']) > 80):
            raise ValueError('behavior_evidence_name')
        if formal and item['event_type'] not in event_types:
            item = dict(item, event_type='other')
        if item['event_type'] not in event_types or item['temporal_status'] not in STATUSES:
            raise ValueError('behavior_evidence_type_or_status')
        quote = item['quote']
        if not quote.strip() or (not formal and len(quote) > 600) or quote not in message.content:
            raise ValueError('behavior_evidence_quote')
        record = {k: v for k, v in item.items() if k != 'source_ref'} | {'quote': quote,
            'version': FORMAL_VERSION if formal else VERSION, 'source_message_id': message.message_id,
            'source_row_id': message.row_id, 'source_session_id': message.session_id,
            'source_role': message.role, 'source_kind': message.source_kind,
            'reported_at': message.timestamp,
            'source_content_digest': hashlib.sha256(message.content.encode('utf8')).hexdigest()}
        if receipt_only:
            excluded_receipts.append(dict(record, exclusion_reason='receipt_not_ordinary_self_report'))
            continue
        if record not in result:
            result.append(record)
    return result


def match(signal, attributes, message):
    """Quote containment binds a clause; conflicting clauses stay unresolved."""
    if attributes.get('behavior_evidence_version') not in {VERSION, FORMAL_VERSION}:
        return None
    digest = hashlib.sha256(message.content.encode('utf8')).hexdigest()
    matches = set()
    for item in attributes.get('behavior_evidence', []):
        if (item.get('version') != attributes['behavior_evidence_version'] or item.get('subject_id') != 'human'
                or message.role != 'user' or message.event_type or message.source_kind != 'chat'
                or signal.behavior_subject != 'human' or item.get('event_type') != signal.behavior_type
                or item.get('source_message_id') != message.message_id
                or item.get('source_content_digest') != digest
                or item.get('source_row_id') != message.row_id
                or item.get('source_session_id') != message.session_id
                or item.get('source_role') != message.role or item.get('source_kind') != message.source_kind
                or item.get('reported_at') != message.timestamp):
            continue
        quote = item.get('quote', '')
        if (not quote or quote not in message.content or not signal.quote
                or not (quote in signal.quote or signal.quote in quote)):
            continue
        matches.add((item['event_type'], item.get('temporal_status', 'unknown')))
    return next(iter(matches)) if len(matches) == 1 else None
