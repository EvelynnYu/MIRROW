"""Multi-axis style vocabulary for Lolita wardrobe scoring v2.

The ontology deliberately keeps aesthetic family, theme, era, palette and
wearing intensity separate.  A light/casual coordinate can still be Sweet,
Classic or Gothic; an old-school coordinate can use any of those families.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Iterable, Mapping


STYLE_FAMILIES = frozenset({"sweet", "classic", "gothic"})
ERA_MODES = frozenset({"old_school", "modern", "historical_revival"})
THEMES = frozenset({
    "academic", "ballet", "bridal", "circus", "country", "cyber",
    "fairytale", "floral", "military", "marine", "nurse", "pirate",
    "punk", "religious", "sailor", "steampunk", "sweets",
})
CULTURAL_REFERENCES = frozenset({"wa", "qi", "zhonghua", "han", "kunqu"})
PALETTE_MODES = frozenset({
    "bittersweet", "duotone", "earth_tone", "jewel_tone", "kuro",
    "monochrome", "pastel", "shiro",
})
INTENSITIES = frozenset({"light", "standard", "ott", "ceremonial"})
FORMALITIES = frozenset({"daily", "outing", "tea_party", "stage", "formal"})


_LEGACY_FAMILY_TAGS = {
    "甜美": ("sweet", 0.85),
    "哥特": ("gothic", 0.85),
    # “优雅” is a mood rather than a true substyle.  Keep the mapping weak so
    # legacy records remain usable without pretending the old tag is precise.
    "优雅": ("classic", 0.55),
}


def _strings(value: Any) -> set[str]:
    if value is None:
        return set()
    if isinstance(value, str):
        return {value} if value else set()
    if isinstance(value, Iterable):
        return {str(item) for item in value if item}
    return set()


def _known(values: Iterable[str], vocabulary: frozenset[str]) -> set[str]:
    return {value for value in values if value in vocabulary}


@dataclass
class StyleProfile:
    """Orthogonal description of a garment or whole coordinate."""

    families: dict[str, float] = field(default_factory=dict)
    era_modes: set[str] = field(default_factory=set)
    themes: set[str] = field(default_factory=set)
    cultural_references: set[str] = field(default_factory=set)
    palette_modes: set[str] = field(default_factory=set)
    intensity: str = "standard"
    formality: str = "daily"
    moods: set[str] = field(default_factory=set)
    source: str = "unknown"
    warnings: list[str] = field(default_factory=list)

    def dominant_family(self) -> str | None:
        if not self.families:
            return None
        return max(self.families, key=self.families.get)

    def as_dict(self) -> dict[str, Any]:
        return {
            "families": dict(sorted(self.families.items())),
            "era_modes": sorted(self.era_modes),
            "themes": sorted(self.themes),
            "cultural_references": sorted(self.cultural_references),
            "palette_modes": sorted(self.palette_modes),
            "intensity": self.intensity,
            "formality": self.formality,
            "moods": sorted(self.moods),
            "source": self.source,
            "warnings": list(self.warnings),
        }


def profile_from_item(item: Mapping[str, Any]) -> StyleProfile:
    """Read a v2 profile, with a conservative bridge for legacy records."""

    raw = item.get("style_profile")
    if isinstance(raw, Mapping):
        raw_families = raw.get("families", raw.get("family", {}))
        families: dict[str, float] = {}
        if isinstance(raw_families, Mapping):
            for name, confidence in raw_families.items():
                if name in STYLE_FAMILIES:
                    try:
                        families[str(name)] = max(0.0, min(1.0, float(confidence)))
                    except (TypeError, ValueError):
                        continue
        else:
            for name in _known(_strings(raw_families), STYLE_FAMILIES):
                families[name] = 1.0

        intensity = str(raw.get("intensity") or "standard")
        formality = str(raw.get("formality") or "daily")
        warnings: list[str] = []
        if intensity not in INTENSITIES:
            warnings.append(f"unknown intensity: {intensity}")
            intensity = "standard"
        if formality not in FORMALITIES:
            warnings.append(f"unknown formality: {formality}")
            formality = "daily"

        return StyleProfile(
            families=families,
            era_modes=_known(_strings(raw.get("era_modes")), ERA_MODES),
            themes=_known(_strings(raw.get("themes")), THEMES),
            cultural_references=_known(
                _strings(raw.get("cultural_references")), CULTURAL_REFERENCES
            ),
            palette_modes=_known(_strings(raw.get("palette_modes")), PALETTE_MODES),
            intensity=intensity,
            formality=formality,
            moods=_strings(raw.get("moods")),
            source="explicit",
            warnings=warnings,
        )

    families: dict[str, float] = {}
    moods: set[str] = set()
    warnings: list[str] = []
    for tag in _strings(item.get("style_tags")):
        mapping = _LEGACY_FAMILY_TAGS.get(tag)
        if mapping:
            family, confidence = mapping
            families[family] = max(families.get(family, 0.0), confidence)
        elif tag in {"华丽", "elo"}:
            moods.add("ornate" if tag == "华丽" else "elegant")
        else:
            warnings.append(f"unmapped legacy style tag: {tag}")

    return StyleProfile(
        families=families,
        themes=_known(_strings(item.get("themes")), THEMES),
        cultural_references=_known(
            _strings(item.get("cultural_references")), CULTURAL_REFERENCES
        ),
        palette_modes=_known(_strings(item.get("palette_modes")), PALETTE_MODES),
        moods=moods,
        source="legacy" if item.get("style_tags") else "unknown",
        warnings=warnings,
    )


def merge_profiles(
    items: Iterable[Mapping[str, Any]],
    *,
    intensity: str | None = None,
    formality: str | None = None,
) -> StyleProfile:
    """Merge item profiles without forcing a single mutually-exclusive style."""

    profiles = [profile_from_item(item) for item in items]
    family_values: dict[str, list[float]] = {}
    for profile in profiles:
        for family, confidence in profile.families.items():
            family_values.setdefault(family, []).append(confidence)

    families = {
        family: round(sum(values) / len(values), 3)
        for family, values in family_values.items()
    }
    merged = StyleProfile(
        families=families,
        era_modes=set().union(*(p.era_modes for p in profiles)) if profiles else set(),
        themes=set().union(*(p.themes for p in profiles)) if profiles else set(),
        cultural_references=(
            set().union(*(p.cultural_references for p in profiles)) if profiles else set()
        ),
        palette_modes=(
            set().union(*(p.palette_modes for p in profiles)) if profiles else set()
        ),
        intensity=intensity if intensity in INTENSITIES else "standard",
        formality=formality if formality in FORMALITIES else "daily",
        moods=set().union(*(p.moods for p in profiles)) if profiles else set(),
        source="merged",
        warnings=[warning for p in profiles for warning in p.warnings],
    )
    return merged
