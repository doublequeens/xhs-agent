"""Immutable v4 design tokens derived from the approved style registry.

The existing ``style_registry`` remains the sole authority for family palette,
font roles, motifs and density/whitespace envelopes.  This module only
projects those values into the v4 structural token contract and adds abstract
scale names consumed by the future deterministic compiler.
"""

from __future__ import annotations

from types import MappingProxyType

from src.schemas.v4.content import canonical_sha256_v4
from src.schemas.v4.layout import (
    ABSTRACT_RADII_V4,
    ABSTRACT_SPACING_SCALE_V4,
    FamilyTokensV4,
    MotifRulesV4,
    OrderedEnvelopeV4,
    TypographyRolesV4,
)
from src.visual_design.style_registry import load_style_registry

# Canonical density-level scale used by authoring family constraints, Q1
# envelope validation, and composition planning. Kept in one place so the
# three sites can never disagree on what low/medium/high mean.
DENSITY_LEVEL_VALUES_V4: MappingProxyType = MappingProxyType(
    {"low": 0.25, "medium": 0.5, "high": 0.75}
)


SEMANTIC_COLOR_POLICY_VERSION_V4 = "wcag-semantic-ink-v1"
UNIVERSAL_ACCESSIBILITY_INK_V4 = ("#111111", "#FFFFFF")


def _from_profile(profile) -> FamilyTokensV4:
    payload = {
        "family": profile.family,
        "palette": profile.palette,
        "font_roles": TypographyRolesV4.model_validate(profile.font_roles),
        "spacing_scale": ABSTRACT_SPACING_SCALE_V4,
        "radii": ABSTRACT_RADII_V4,
        "motif_rules": MotifRulesV4(
            allowed=profile.allowed_motifs,
            prohibited=profile.prohibited_patterns,
        ),
        "whitespace_envelope": OrderedEnvelopeV4(
            low=profile.whitespace_range[0],
            high=profile.whitespace_range[1],
        ),
        "density_envelope": OrderedEnvelopeV4(
            low=profile.density_range[0],
            high=profile.density_range[1],
        ),
        "composition_principles": profile.composition_principles,
    }
    # Build the digest from the fully normalized model payload so every
    # canonical registry entry has one deterministic revision identity.
    normalized = FamilyTokensV4.model_construct(
        **payload,
        canonical_sha256="0" * 64,
    ).model_dump(mode="json", exclude={"canonical_sha256"})
    return FamilyTokensV4(
        **payload,
        canonical_sha256=canonical_sha256_v4(normalized),
    )


def _build_registry() -> MappingProxyType[str, FamilyTokensV4]:
    profiles = load_style_registry()
    tokens = {_family: _from_profile(profile) for _family, profile in profiles.items()}
    if len(tokens) != 6:
        raise ValueError("v4 family token registry must contain exactly six families")
    return MappingProxyType(tokens)


FAMILY_TOKENS = _build_registry()
TOKENS = FAMILY_TOKENS
FAMILY_TOKEN_REGISTRY = FAMILY_TOKENS


def get_family_tokens(family: str) -> FamilyTokensV4:
    try:
        return FAMILY_TOKENS[family]
    except KeyError:
        raise ValueError("unknown v4 template family") from None


def load_family_tokens() -> MappingProxyType[str, FamilyTokensV4]:
    """Return the read-only token registry."""

    return FAMILY_TOKENS


def _relative_luminance(color: str) -> float:
    channels = [int(color[index : index + 2], 16) / 255 for index in (1, 3, 5)]
    linear = [
        channel / 12.92
        if channel <= 0.04045
        else ((channel + 0.055) / 1.055) ** 2.4
        for channel in channels
    ]
    return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]


def semantic_contrast_ratio_v4(foreground: str, background: str) -> float:
    brighter, darker = sorted(
        (_relative_luminance(foreground), _relative_luminance(background)),
        reverse=True,
    )
    return (brighter + 0.05) / (darker + 0.05)


def resolve_semantic_colors_v4(tokens: FamilyTokensV4) -> MappingProxyType[str, str]:
    """Resolve deterministic background/body/display/accent semantic inks."""

    background = tokens.palette[-1]
    candidates = (*tokens.palette[1::-1], *UNIVERSAL_ACCESSIBILITY_INK_V4)

    def choose(threshold: float) -> str:
        for candidate in candidates:
            if semantic_contrast_ratio_v4(candidate, background) >= threshold:
                return candidate
        raise ValueError("no deterministic semantic foreground satisfies contrast policy")

    # Run 2026-09-23T0323: display previously graded at 3.0 while Q2's
    # canonical policy enforces a uniform 4.5 — soft_pink's #EE5C5C display
    # ink (3.189) passed the resolver and then died as an unfixable
    # LOW_CONTRAST (layout repairs cannot change colors). The resolver is
    # the single color authority: grade EVERY role at the Q2 body threshold
    # so family inks below it fall back to the accessibility ink up front.
    body = choose(4.5)
    display = choose(4.5)
    accent = choose(4.5)
    return MappingProxyType(
        {
            "background": background,
            "body": body,
            "display": display,
            "heading": display,
            "caption": body,
            "accent": accent,
        }
    )


__all__ = [
    "FAMILY_TOKENS",
    "FAMILY_TOKEN_REGISTRY",
    "TOKENS",
    "get_family_tokens",
    "load_family_tokens",
    "SEMANTIC_COLOR_POLICY_VERSION_V4",
    "UNIVERSAL_ACCESSIBILITY_INK_V4",
    "resolve_semantic_colors_v4",
    "semantic_contrast_ratio_v4",
]
