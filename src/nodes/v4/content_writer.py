"""Persist an approved v4 terminal state using the established memory schema."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict
from typing import Any

from memory.memory_manager import XHSMemoryManager
from memory.models import ContentRecord
from src.domain.topic_metadata import get_topic_metadata
from src.nodes.v4.final_guard import (
    V4FinalGuardError,
    V4FinalGuardResult,
    verify_v4_final_policy,
)
from src.schemas.content_lock import ContentLock
from src.schemas.content_atoms import canonical_sha256
from src.schemas.scene_graph import TextElement
from src.schemas.v4.layout import CarouselDesignPlanV4, FamilyTokensV4
from src.visual_runtime.artifact_identity import (
    ArtifactBindingError,
    ArtifactPaths,
    read_verified_artifact_snapshot,
    revalidate_artifact_paths,
)


_PACKAGE_FIELDS = (
    "topic",
    "topic_id",
    "angle",
    "angle_id",
    "target_group",
    "core_pain",
    "title",
    "cover_copy",
    "content",
    "hashtags",
)
_LOCK_FIELDS = _PACKAGE_FIELDS


def _value(source: Any, key: str) -> Any:
    if isinstance(source, Mapping):
        return source.get(key)
    return getattr(source, key, None)


def _required_package(state: Mapping[str, Any]) -> dict[str, Any]:
    package = state.get("publish_package")
    if not isinstance(package, Mapping):
        raise ValueError("v4 content writer requires publish_package metadata")
    result = dict(package)
    for key in _PACKAGE_FIELDS:
        if key not in result or result[key] in (None, ""):
            raise ValueError(f"v4 content writer requires publish_package.{key}")
    hashtags = result["hashtags"]
    if not isinstance(hashtags, (list, tuple)) or any(
        type(item) is not str for item in hashtags
    ):
        raise ValueError("v4 content writer requires publish_package.hashtags as text")
    result["hashtags"] = list(hashtags)
    return result


def _require_r2_compliance_status(state: Mapping[str, Any]) -> str:
    audit = _value(state.get("r2_output"), "compliance_audit")
    status = _value(audit, "compliance_status")
    if type(status) is not str or not status:
        raise ValueError(
            "v4 content writer requires r2_output.compliance_audit.compliance_status"
        )
    if _value(audit, "block_publish") is True:
        raise ValueError("v4 content writer refuses an R2-blocked terminal state")
    return status


def _require_trends(state: Mapping[str, Any]) -> list[Any]:
    trends = state.get("trends")
    if not isinstance(trends, Sequence) or isinstance(trends, (str, bytes)) or not trends:
        raise ValueError("v4 content writer requires trends metadata")
    return list(trends)


def _json_value(value: Any, label: str) -> Any:
    if hasattr(value, "model_dump"):
        return value.model_dump(mode="json")
    if isinstance(value, Mapping):
        return dict(value)
    raise ValueError(f"v4 content writer requires {label} metadata")


def _assert_package_matches_lock(package: Mapping[str, Any], lock: ContentLock) -> None:
    if type(lock) is not ContentLock:
        raise ValueError("v4 content writer requires an exact ContentLock")
    for field in _LOCK_FIELDS:
        package_value = package[field]
        lock_value = getattr(lock, field)
        if field == "hashtags":
            package_value = tuple(package_value)
        if package_value != lock_value:
            raise ValueError(f"publish_package.{field} differs from the locked visible copy")


def _require_family_tokens(
    state: Mapping[str, Any],
    *,
    design: CarouselDesignPlanV4,
    direction_family: str,
    render_manifest: Any,
) -> FamilyTokensV4:
    tokens = state.get("family_tokens")
    if type(tokens) is not FamilyTokensV4:
        raise ValueError("v4 content writer requires exact FamilyTokensV4")
    try:
        tokens.validate_integrity()
    except Exception as error:
        raise ValueError("v4 content writer received invalid FamilyTokensV4") from error
    if tokens.family != direction_family:
        raise ValueError("v4 family tokens differ from VisualDirectionPlan family")
    if design.family_tokens_sha256 != tokens.canonical_sha256:
        raise ValueError("v4 family tokens differ from CarouselDesignPlan")
    if render_manifest.family_tokens_sha256 != tokens.canonical_sha256:
        raise ValueError("v4 family tokens differ from RenderManifest")
    return tokens


def _checked_paths_from_result(
    result: V4FinalGuardResult,
) -> tuple[str, ...]:
    paths = result.inputs.artifact_paths
    if type(paths) is not ArtifactPaths:
        raise ValueError("v4 content writer requires exact ArtifactPaths")
    try:
        paths = revalidate_artifact_paths(paths)
    except Exception as error:
        raise ValueError("v4 artifact paths are stale or unsafe") from error

    verified: list[str] = []
    for page in result.inputs.render_manifest.pages:
        relative = page.path
        candidate = paths.revision_root / relative
        try:
            candidate.relative_to(paths.revision_root)
            read_verified_artifact_snapshot(
                candidate,
                page.sha256,
                containment_root=paths.revision_root,
            )
            resolved = candidate.resolve(strict=True)
            resolved.relative_to(paths.revision_root.resolve(strict=True))
        except (ArtifactBindingError, OSError, RuntimeError, ValueError) as error:
            detail = str(getattr(error, "__cause__", None) or error)
            raise ValueError(
                f"v4 rendered page artifact verification failed: {detail}"
            ) from error
        verified.append(str(resolved))
    if not verified:
        raise ValueError("v4 content writer requires rendered page artifacts")
    return tuple(verified)


def verified_rendered_paths_v4(state: Mapping[str, Any]) -> tuple[str, ...]:
    """Recompute Final Guard and return only verified absolute page paths."""

    try:
        result = verify_v4_final_policy(state)
    except V4FinalGuardError as error:
        # Final Guard intentionally exposes a sanitized top-level error.  Keep
        # the adapter's public failure diagnostic bounded while making clear
        # that the terminal contract/byte digests are part of the boundary.
        raise ValueError(
            "v4 Final Guard failed terminal contract or artifact sha256 verification"
        ) from error
    return _checked_paths_from_result(result)


def _terminal_metadata_v4(
    result: V4FinalGuardResult,
    *,
    topic_metadata: Mapping[str, Any],
    profile_version: str,
    content_contract: Any,
) -> dict[str, Any]:
    inputs = result.inputs
    return {
        "workflow_version": "llm_scene_v4",
        "domain": topic_metadata["domain"],
        "subdomain": topic_metadata["subdomain"],
        "content_intent": topic_metadata["content_intent"],
        "profile_version": profile_version,
        "risk_level": topic_metadata["risk_level"],
        "content_contract": content_contract,
        "final_policy_attestation": result.attestation.model_dump(mode="json"),
        "contract_sha256": {
            "content_atom_set": inputs.content_atom_set.canonical_sha256,
            "visual_direction_plan": inputs.visual_direction_plan.canonical_sha256,
            "asset_manifest": canonical_sha256(inputs.asset_manifest),
            "carousel_design_plan": inputs.carousel_design_plan.canonical_sha256,
            "design_plan_qa": inputs.design_plan_qa.canonical_sha256,
            "render_manifest": inputs.render_manifest.canonical_sha256,
            "render_qa": inputs.render_qa.canonical_sha256,
            "visual_critique": inputs.visual_critique.canonical_sha256,
            "content_lock": inputs.content_lock.canonical_sha256,
        },
    }


def build_content_record_v4(
    state: Mapping[str, Any], *, content_id: str, created_at: str
) -> ContentRecord:
    """Build the established memory schema from one approved v4 terminal state."""

    if not isinstance(state, Mapping):
        raise ValueError("v4 content writer requires a state mapping")
    try:
        result = verify_v4_final_policy(state)
    except V4FinalGuardError as error:
        raise ValueError(
            "v4 Final Guard failed terminal contract or artifact sha256 verification"
        ) from error
    package = _required_package(state)
    paths = _checked_paths_from_result(result)
    direction = result.inputs.visual_direction_plan
    design = result.inputs.carousel_design_plan
    render_manifest = result.inputs.render_manifest
    tokens = _require_family_tokens(
        state,
        design=design,
        direction_family=direction.template_family,
        render_manifest=render_manifest,
    )
    lock = result.inputs.content_lock
    _assert_package_matches_lock(package, lock)
    topic_metadata = get_topic_metadata(_require_trends(state), package["topic_id"])
    domain_context = state.get("domain_context")
    profile_version = _value(domain_context, "profile_version")
    if type(profile_version) is not str or not profile_version:
        raise ValueError("v4 content writer requires domain_context.profile_version")
    compliance_status = _require_r2_compliance_status(state)
    content_contract = _json_value(
        package.get("content_contract"), "publish_package.content_contract"
    )
    density_summary = [
        sum(isinstance(element, TextElement) for element in page.scene.elements)
        for page in design.pages
    ]
    color_summary = {
        "palette": list(tokens.palette),
        "page_backgrounds": [page.scene.background for page in design.pages],
    }
    embedding_text = " ".join(
        [
            package["topic"],
            package["angle"],
            package["target_group"],
            package["core_pain"],
            package["title"],
            " ".join(package["hashtags"]),
        ]
    )
    return ContentRecord(
        content_id=content_id,
        status="reviewed",
        created_at=created_at,
        topic=package["topic"],
        topic_id=package["topic_id"],
        angle=package["angle"],
        angle_id=package["angle_id"],
        domain=topic_metadata["domain"],
        subdomain=topic_metadata["subdomain"],
        content_intent=topic_metadata["content_intent"],
        profile_version=profile_version,
        risk_level=topic_metadata["risk_level"],
        target_group=package["target_group"],
        core_pain=package["core_pain"],
        title=package["title"],
        cover_copy=package["cover_copy"],
        content=package["content"],
        hashtags=list(package["hashtags"]),
        content_format=package.get("content_format", "educational_cards"),
        visual_style=package.get("visual_style", "domain_editorial"),
        card_count=len(paths),
        storyboards=[],
        image_paths=list(paths),
        compliance_status=compliance_status,
        embedding_text=embedding_text,
        metadata=_terminal_metadata_v4(
            result,
            topic_metadata=topic_metadata,
            profile_version=profile_version,
            content_contract=content_contract,
        ),
        template_family=direction.template_family,
        page_count=len(paths),
        direction_signature=direction.canonical_sha256,
        design_signature=design.canonical_sha256,
        density_summary=density_summary,
        color_summary=color_summary,
    )


def content_writer_v4_node(
    state: Mapping[str, Any],
    *,
    database_factory: Callable[[], XHSMemoryManager] | None = None,
) -> dict[str, bool]:
    """Persist and verify one deterministic approved subject in both stores."""
    result = verify_v4_final_policy(state)
    identity = result.inputs.artifact_paths.identity
    subject = {"version": "v4-memory-subject-1", "run_id": identity.run_id,
               "candidate_id": identity.candidate_id, "revision_id": identity.revision_id,
               "final_policy_attestation_sha256": result.attestation.canonical_sha256}
    record = build_content_record_v4(state, content_id="v4_" + canonical_sha256(subject),
                                     created_at=result.decision.decided_at)
    if record.metadata["final_policy_attestation"] != result.attestation.model_dump(mode="json"):
        raise ValueError("verified subject changed while building record")
    database = database_factory() if database_factory is not None else XHSMemoryManager("data/xhs_memory.db")
    database.init_db("memory/schema.sql")
    database.save_generated_content_if_absent(record)
    stored = database.get_content_by_id(record.content_id)
    expected = asdict(record)
    lifecycle = {"status", "reviewed_at", "published_at", "post_id", "url"}
    if stored is None or any(stored.get(key) != value for key, value in expected.items() if key not in lifecycle):
        raise RuntimeError("conflicting or unverifiable structured content")
    def verify_vector() -> bool:
        found = vector.collection.get(ids=[record.content_id], include=["documents", "metadatas"])
        if not found["ids"]:
            return False
        if len(found["ids"]) != 1 or found["documents"][0] != record.embedding_text:
            raise RuntimeError("conflicting vector document")
        metadata = found["metadatas"][0] or {}
        if any(metadata.get(key) != expected_metadata[key] for key in immutable_metadata):
            raise RuntimeError("conflicting vector metadata")
        return True

    try:
        vector = database._create_vector_memory()
        expected_metadata = database._build_vector_metadata(asdict(record))
        immutable_metadata = set(expected_metadata) - {"status", "published_at", "performance_level"}
        if not verify_vector():
            vector.add_content_if_absent(content_id=record.content_id, embedding_text=record.embedding_text,
                                         metadata=expected_metadata)
        if not verify_vector():
            raise RuntimeError("vector write could not be confirmed")
        stored = database.get_content_by_id(record.content_id)
        if stored is None or any(stored.get(key) != value for key, value in expected.items() if key not in lifecycle):
            raise RuntimeError("structured write could not be confirmed")
    except Exception as error:
        try:
            database.log_event("v4_vector_recovery_pending", record.content_id,
                               {"error_type": type(error).__name__, "subject": subject})
        except Exception as evidence_error:
            error.add_note(f"failed to record recovery evidence: {evidence_error}")
        raise RuntimeError("v4 vector persistence or verification failed") from error
    return {"data_writed": True, "current_node": "CONTENT_WRITER"}


__all__ = [
    "build_content_record_v4",
    "content_writer_v4_node",
    "verified_rendered_paths_v4",
]
