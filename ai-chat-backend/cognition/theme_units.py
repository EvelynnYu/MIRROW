"""Content identities for existing book sections, without a second book store."""
from . import books
from .topics import sections


def units(rows):
    from .maintenance import digest
    result = []
    for row in rows:
        for section, body in sections(row['body']):
            if not body.strip():
                continue
            identity = {'domain': row['domain'], 'entry_id': row['entry_id'], 'section': section}
            content = {key: row.get(key) for key in
                       ('name', 'subject_id', 'knower_id', 'kind', 'basis', 'scope', 'core')}
            content.update(section=section, body=body, topics=[t for t in row.get('topics', [])
                                                              if t.get('section', '') == section])
            # An other-page receipt describes the latest edited theme's basis;
            # it cannot change the meaning or sources of untouched siblings.
            bound_content = {k: v for k, v in content.items() if k != 'basis' or row['domain'] != 'other'}
            result.append({**identity, **content, 'key': digest(identity), 'digest': digest(bound_content),
                           'reference': row['n'], 'topics': [t for t in row.get('topics', [])
                                                          if t.get('section', '') == section]})
    return result


def binding(unit):
    return {key: unit[key] for key in ('key', 'digest', 'domain', 'entry_id', 'section')}


def source_refs(rows):
    grouped = {}
    for unit in units(rows):
        grouped.setdefault((unit['domain'], unit['entry_id']), []).append(binding(unit))
    return [{**{key: row.get(key) for key in
                ('n', 'domain', 'name', 'entry_id', 'revision', 'subject_id', 'basis')},
             'themes': grouped.get((row['domain'], row['entry_id']), [])} for row in rows]


def available(bindings, current_sources):
    current = {b['key']: b['digest'] for row in current_sources for b in row.get('themes', [])}
    return bool(bindings) and all(current.get(b.get('key')) == b.get('digest') for b in bindings)
