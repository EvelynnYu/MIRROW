"""Bounded handoff contract from the wardrobe module to the main chat."""

from __future__ import annotations

from typing import Any, Mapping, Sequence
from uuid import uuid4


def build_assessment_event(
    assessment: Mapping[str, Any],
    items: Sequence[Mapping[str, Any]],
    *,
    mode: str,
    occasion: str | None,
    assessment_id: str | None = None,
) -> dict[str, Any]:
    """Project a full score report into the only payload main chat may receive."""
    event_id = assessment_id or uuid4().hex
    validity = assessment.get("validity") or {}
    return {
        "type": "wardrobe_assessment",
        "version": str(assessment.get("version") or "2.0"),
        "session_id": event_id,
        "initiated_by": "用户",
        "intent": {"mode": mode, "occasion": occasion},
        "items": [
            {
                "name": item.get("name") or "未命名单品",
                "category": item.get("category"),
            }
            for item in items
        ],
        "result": {
            "validity": validity.get("status"),
            "validity_reasons": list(validity.get("reasons") or [])[:5],
            "provisional_score": assessment.get("provisional_score"),
            "score_range": assessment.get("score_range"),
            "coverage": assessment.get("coverage"),
            "profile": assessment.get("profile") or {},
            "strengths": list(assessment.get("strengths") or [])[:5],
            "adjustments": list(assessment.get("adjustments") or [])[:5],
            "unknowns": list(assessment.get("unknowns") or [])[:8],
        },
        "artifact_ref": f"wardrobe-session://{event_id}",
    }


__all__ = ["build_assessment_event"]


def build_persona_review_event(
    review: Mapping[str, Any],
    items: Sequence[Mapping[str, Any]],
    *,
    mode: str,
    occasion: str | None,
    reviewer_name: str,
    assessment_id: str | None = None,
) -> dict[str, Any]:
    """Create a compact chat handoff without images, IDs or persona instructions."""
    if review.get('version') == 'mvp-2':
        from ..persona_review_mvp import mask_unavailable_scores
        review = mask_unavailable_scores(review)
    event_id = assessment_id or uuid4().hex
    return {
        "type": "wardrobe_persona_review",
        "version": "2.0" if review.get('version') == 'mvp-2' else "1.0",
        "session_id": event_id,
        "initiated_by": "用户",
        "reviewer": reviewer_name or "评审者",
        "intent": {"mode": mode, "occasion": occasion},
        "items": [
            {
                "name": item.get("name") or "未命名单品",
                "category": item.get("category"),
            }
            for item in items
        ],
        "review": {
            key: review.get(key)
            for key in (
                "validity", "score", "coverage", "score_range",
                "first_impression", "favorite", "concern", "suggestion",
                "unknowns", "breakdown", "guardrail_reasons",
            ) + (('version', 'status', 'score_basis', 'preview_check', 'weather') if review.get('version') == 'mvp-2' else ())
              + (('evidence_contract', 'garment_checks', 'evidence_rendered_item_ids')
                 if review.get('evidence_contract') else ())
        },
        "artifact_ref": f"wardrobe-session://{event_id}",
    }


__all__.append("build_persona_review_event")
