"""Per-read identity deduplication; stored records and search units stay whole."""
from dataclasses import replace


def select_unseen_sections(hit, seen):
    """Keep each page/revision/section once, retaining its full qualifiers."""
    document = hit.document
    if document.source_layer != 'cognition' or not document.reading_sections:
        return hit, ()
    sections = tuple((identity, text) for identity, text in document.reading_sections
                     if (identity, text) not in seen)
    if not sections:
        return None, ()
    if sections == document.reading_sections:
        return hit, sections
    name, theme = document.summaries[:2]
    title = name + (f' · {theme}' if theme else '')
    body = '\n\n'.join(text for _, text in sections)
    return replace(hit, document=replace(document, display_text=f'{title}：{body}')), sections


def visible_legacy_event_ids(document, block, normalize):
    """Old records have no nodes; count only their actually displayed text."""
    if document.source_layer != 'event' or document.event_nodes or document.recurrence_members:
        return ()
    if len(document.event_ids) == 1 and block.split('\n', 1)[-1].strip():
        return document.event_ids
    return tuple(eid for eid, text in zip(document.event_ids, document.summaries)
                 if text and normalize(text) in block)
