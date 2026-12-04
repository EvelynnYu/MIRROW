"""Orchestrator for the evidence-aware Lolita coordinate assessment v2.

The pure domain engine is exposed through a parallel API/MCP entry point while
the legacy scorer remains available during UI migration.
"""

from __future__ import annotations

from typing import Any, Iterable, Mapping

from .style_ontology import merge_profiles
from .v2_contracts import EvaluationIntent, OutfitAssessment
from .v2_coordination import balance_axis, color_axis, completion_axis, theme_axis
from .v2_structure import check_validity, silhouette_axis


def assess_outfit(
    items: Iterable[Mapping[str, Any]],
    intent: EvaluationIntent | None = None,
) -> OutfitAssessment:
    """Assess one selected coordinate without reading wardrobe or weather state."""

    selected = list(items)
    intent = intent or EvaluationIntent()
    mode = intent.normalized_mode()
    validity = check_validity(selected)
    intensity = {
        "light": "light",
        "ott": "ott",
        "ceremonial": "ceremonial",
    }.get(mode, "standard")
    profile = merge_profiles(
        selected,
        intensity=intensity,
        formality=(
            "daily" if mode == "light"
            else "formal" if mode == "ceremonial"
            else "outing"
        ),
    )
    if mode == "old_school":
        profile.era_modes.add("old_school")

    if validity.status == "invalid":
        return OutfitAssessment(
            version="2.0",
            validity=validity,
            profile=profile,
            axes=[],
            provisional_score=None,
            score_range=None,
            coverage=0.0,
            strengths=[],
            adjustments=list(validity.reasons),
            unknowns=list(validity.unknowns),
        )

    axes = [
        silhouette_axis(selected),
        color_axis(selected, mode),
        theme_axis(selected),
        balance_axis(selected, mode),
        completion_axis(selected, mode, intent),
    ]
    known_points = sum(axis.known_points for axis in axes)
    known_max = sum(axis.known_max for axis in axes)
    unknown_max = 100 - known_max
    coverage = known_max / 100
    provisional = round(100 * known_points / known_max) if known_max else None
    score_range = (round(known_points), round(known_points + unknown_max))

    criteria = [criterion for axis in axes for criterion in axis.criteria]
    strengths = [c.finding for c in criteria if c.status == "pass"][:5]
    adjustments = [
        c.finding for c in criteria if c.status in {"fail", "partial"}
    ][:5]
    unknowns = list(validity.unknowns) + [
        c.finding for c in criteria if c.status == "unknown"
    ]

    return OutfitAssessment(
        version="2.0",
        validity=validity,
        profile=profile,
        axes=axes,
        provisional_score=provisional,
        score_range=score_range,
        coverage=coverage,
        strengths=strengths,
        adjustments=adjustments,
        unknowns=unknowns,
    )


__all__ = ["EvaluationIntent", "OutfitAssessment", "assess_outfit", "check_validity"]
