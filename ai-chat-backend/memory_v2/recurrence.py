"""Recurring-scene read projection, independent from occurrence threads.

A family label is a model-produced navigation tag, not a claim that two
events are the same occurrence or that the archive covers all life events.
"""
from __future__ import annotations

import json
import math
import sqlite3
from contextlib import closing
from pathlib import Path


def validated_label(label, confidence):
    if (not isinstance(label, str) or not 2 <= len(label.strip()) <= 32 or "\n" in label
            or type(confidence) not in (int, float) or not math.isfinite(confidence)
            or not 0.85 <= confidence <= 1):
        return ""
    return label.strip()


def labels_from_attributes(attributes):
    labels = {validated_label(item.get("recurrence_label"), item.get("recurrence_confidence"))
              for item in attributes}
    labels.discard("")
    # A changing long thread is not one repetitive family if its nodes disagree.
    return next(iter(labels)) if len(labels) == 1 and all(
        validated_label(item.get("recurrence_label"), item.get("recurrence_confidence"))
        for item in attributes) else ""


def catalog(paths, *, limit=24):
    labels = []
    for raw in paths:
        path = Path(raw).resolve()
        if not path.is_file():
            continue
        try:
            with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
                rows = db.execute("SELECT attributes_json FROM events e WHERE COALESCE("
                    "(SELECT status FROM event_status_log s WHERE s.event_id=e.id "
                    "ORDER BY created_at DESC,id DESC LIMIT 1),'active')='active' "
                    "ORDER BY reported_at DESC LIMIT 200").fetchall()
            for row in rows:
                item = json.loads(row[0])
                label = validated_label(item.get("recurrence_label"), item.get("recurrence_confidence"))
                if label and label not in labels:
                    labels.append(label)
        except (sqlite3.Error, OSError, ValueError, TypeError):
            continue
    return tuple(labels[:limit])


def family_key(document):
    """Return the source-backed recurrence family identity, if eligible."""

    if (document.source_layer != "event" or not document.recurrence_label
            or document.recurrence_members):
        return None
    return (document.recurrence_label, tuple(sorted(document.subject_ids)),
            tuple(sorted(document.participant_ids)), tuple(sorted(document.source_scope_ids)))


def diversify_ranked_documents(documents, limit):
    """Reserve shortlist room before truncation, without rewriting relevance.

    Only already trusted families share a soft quota. Keep several members for
    development/exact-instance reading; unused room goes back to original rank.
    Output keeps original relative order, not a synthetic relevance score.
    """
    if limit <= 0:
        raise ValueError('candidate shortlist limit must be positive')
    if len(documents) <= limit:
        return tuple(documents)
    quota = max(2, limit // 4)
    counts, chosen = {}, set()
    for position, document in enumerate(documents):
        key = family_key(document)
        if key is not None and counts.get(key, 0) >= quota:
            continue
        chosen.add(position)
        if key is not None:
            counts[key] = counts.get(key, 0) + 1
        if len(chosen) == limit:
            break
    if len(chosen) < limit:
        for position in range(len(documents)):
            chosen.add(position)
            if len(chosen) == limit:
                break
    return tuple(documents[position] for position in sorted(chosen))
