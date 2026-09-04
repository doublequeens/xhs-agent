"""Blind shadow comparison and Critic calibration for the v4 evaluation."""

from .v4_campaign import (
    AttemptEvidenceV4,
    BaselinePageV4,
    BlindDecisionV4,
    CampaignCaseEvidenceV4,
    CampaignCaseV4,
    CampaignEvidenceV4,
    CampaignManifestV4,
    campaign_page_key,
    load_campaign_manifest,
)
from .v4_calibration import (
    CalibrationResult,
    ReleaseGateResult,
    evaluate_calibration,
    evaluate_release_gate,
    load_quality_manifest,
)
from .v4_comparison import (
    BlindComparisonReport,
    VariantBundle,
    VariantPage,
    build_blind_report,
    compose_contact_sheets,
)

__all__ = [
    "AttemptEvidenceV4",
    "BaselinePageV4",
    "BlindComparisonReport",
    "BlindDecisionV4",
    "CalibrationResult",
    "CampaignCaseEvidenceV4",
    "CampaignCaseV4",
    "CampaignEvidenceV4",
    "CampaignManifestV4",
    "ReleaseGateResult",
    "VariantBundle",
    "VariantPage",
    "build_blind_report",
    "campaign_page_key",
    "compose_contact_sheets",
    "evaluate_calibration",
    "evaluate_release_gate",
    "load_quality_manifest",
    "load_campaign_manifest",
]
