"""Read confirmed relationships after box ranking; no new edges or counts."""
from dataclasses import replace
from .recall import EventRecallIndex


def group_hits(hits, documents, query):
    expansion = replace(query, date_from='', date_to='', subject_ids=(), event_types=(), located_box_id='')
    events = {d.document_id: d for d in documents
              if d.source_layer == 'event' and d.event_nodes
              and EventRecallIndex._matches_filters(d, expansion)}
    parent = {key: key for key in events}

    def root(key):
        while parent[key] != key:
            parent[key] = parent[parent[key]]
            key = parent[key]
        return key

    relations = {}
    for key, doc in events.items():
        for node in doc.event_nodes:
            for kind, identity in [('thread', node.thread_id), ('activity', node.activity_id)]:
                if not identity:
                    continue
                relation = (kind, identity)
                if relation in relations:
                    parent[root(key)] = root(relations[relation])
                else:
                    relations[relation] = key
    components = {}
    for key, doc in events.items():
        components.setdefault(root(key), []).append(doc)
    grouped, output = {}, []
    for hit in hits:
        key = hit.document.document_id
        if key not in events:
            output.append(hit)
            continue
        component = root(key)
        if component not in grouped:
            grouped[component] = []
            output.append(component)
        grouped[component].append(hit)

    def combine(component):
        seeds = grouped[component]
        leader = seeds[0]
        # Dates and actor/category filters locate a box. A confirmed chain can
        # include another actor's response; deleted/quarantined originals stay
        # excluded from every expansion member.
        members = [d for d in components[component] if EventRecallIndex._matches_filters(d, expansion)]
        if not members:
            return leader
        document = joined_document(leader.document, members, tuple(dict.fromkeys(
            n.event_id for seed in seeds for n in seed.document.event_nodes)))
        return replace(leader, document=document)
    return tuple(combine(item) if isinstance(item, str) else item for item in output)


def joined_document(leader, members, matched_event_ids=()):
    """Assemble a read view after its thread or activity membership is established."""
    members.sort(key=lambda d: (min((n.reported_at for n in d.event_nodes), default=''), d.document_id))
    nodes = tuple({n.event_id: n for d in members for n in d.event_nodes}.values())
    def union(field):
        return tuple(dict.fromkeys(value for d in members for value in getattr(d, field)))
    threads = tuple(dict.fromkeys(n.thread_id for n in nodes if n.thread_id))
    activities = tuple(dict.fromkeys(n.activity_id for n in nodes if n.activity_id))
    identity = ('thread:' + threads[0] if len(threads) == 1 else
                'activity:' + activities[0] if activities else leader.document_id)
    if len(threads) > 1:
        identity = 'group:' + min(d.document_id for d in members)
    return replace(leader, document_id=identity,
        tool_receipts_only=all(d.tool_receipts_only for d in members),
        **{field: union(field) for field in ('event_ids', 'source_message_ids', 'source_anchors',
            'subject_ids', 'participant_ids', 'event_types', 'facets', 'source_kinds',
            'reviewed_event_ids', 'reviewed_source_versions', 'source_scope_ids', 'topics', 'keywords')},
        summaries=tuple(n.summary for n in nodes), event_nodes=nodes,
        display_text='\n'.join(dict.fromkeys(d.display_text for d in members if d.display_text)),
        search_addenda=union('search_addenda'),
        active_date_from=min(d.active_date_from for d in members),
        active_date_to=max(d.active_date_to for d in members),
        date_from=min(d.date_from for d in members), date_to=max(d.date_to for d in members),
        confidence=min(d.confidence for d in members),
        recorded_music=tuple(x for d in members for x in d.recorded_music),
        matched_event_ids=matched_event_ids,
        recollections=tuple({r.identity: r for d in members for r in d.recollections}.values()))
