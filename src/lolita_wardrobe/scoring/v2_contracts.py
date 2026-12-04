"""Result contracts for evidence-aware Lolita scoring v2."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from .style_ontology import StyleProfile


@dataclass(frozen=True)
class EvaluationIntent:
    """User-selected evaluation target for this invited wardrobe session."""

    mode: str = "standard"
    occasion: str | None = None
    explicit: bool = False

    def normalized_mode(self) -> str:
        aliases = {"casual": "light", "daily": "light", "hime": "ott"}
        mode = aliases.get(self.mode, self.mode)
        allowed = {"light", "standard", "old_school", "ott", "ceremonial"}
        return mode if mode in allowed else "standard"


@dataclass
class ValidityResult:
    status: str
    reasons: list[str] = field(default_factory=list)
    unknowns: list[str] = field(default_factory=list)


@dataclass
class CriterionResult:
    key: str
    label: str
    max_points: float
    awarded: float | None
    status: str
    finding: str


@dataclass
class AxisResult:
    key: str
    label: str
    max_points: float
    criteria: list[CriterionResult]

    @property
    def known_points(self) -> float:
        return sum(c.awarded or 0 for c in self.criteria)

    @property
    def known_max(self) -> float:
        return sum(c.max_points for c in self.criteria if c.awarded is not None)

    @property
    def unknown_max(self) -> float:
        return self.max_points - self.known_max

    def as_dict(self) -> dict[str, Any]:
        return {
            "key": self.key,
            "label": self.label,
            "max_points": self.max_points,
            "known_points": round(self.known_points, 2),
            "known_max": round(self.known_max, 2),
            "unknown_max": round(self.unknown_max, 2),
            "criteria": [c.__dict__ for c in self.criteria],
        }


@dataclass
class OutfitAssessment:
    version: str
    validity: ValidityResult
    profile: StyleProfile
    axes: list[AxisResult]
    provisional_score: int | None
    score_range: tuple[int, int] | None
    coverage: float
    strengths: list[str]
    adjustments: list[str]
    unknowns: list[str]

    def as_dict(self) -> dict[str, Any]:
        return {
            "version": self.version,
            "validity": self.validity.__dict__,
            "profile": self.profile.as_dict(),
            "axes": [axis.as_dict() for axis in self.axes],
            "provisional_score": self.provisional_score,
            "score_range": list(self.score_range) if self.score_range else None,
            "coverage": round(self.coverage, 3),
            "strengths": self.strengths,
            "adjustments": self.adjustments,
            "unknowns": self.unknowns,
        }


def criterion(
    key: str,
    label: str,
    max_points: float,
    awarded: float | None,
    finding: str,
) -> CriterionResult:
    if awarded is None:
        status = "unknown"
    elif awarded >= max_points * 0.8:
        status = "pass"
    elif awarded <= max_points * 0.35:
        status = "fail"
    else:
        status = "partial"
    return CriterionResult(key, label, max_points, awarded, status, finding)
