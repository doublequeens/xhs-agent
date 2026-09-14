"""Checkpoint serializer must round-trip the frozen artifact-identity dataclasses.

Run 26 (2026-09-09) logged ``Blocked deserialization of
src.visual_runtime.artifact_identity.ArtifactIdentity/ArtifactPaths`` after
``asset_resolver``: ``trusted_schema_classes`` only enumerates pydantic
``BaseModel`` subclasses, but these two frozen dataclasses also cross the
checkpoint boundary as typed msgpack blobs.  Without the allowlist entry the
values come back degraded (dict / None) and downstream contract checks lose
the trusted artifact identity.
"""

from __future__ import annotations

from pathlib import Path

from src.checkpoint_serde import checkpoint_serializer, trusted_schema_classes
from src.visual_runtime.artifact_identity import ArtifactIdentity, ArtifactPaths


def _paths() -> ArtifactPaths:
    identity = ArtifactIdentity(run_id="r1", candidate_id="candidate-1", revision_id="revision-1")
    return ArtifactPaths(
        base_root=Path("/tmp/x"),
        identity=identity,
        run_root=Path("/tmp/x/r1"),
        candidate_root=Path("/tmp/x/r1/candidate-1"),
        revision_root=Path("/tmp/x/r1/candidate-1/revision-1"),
        asset_root=Path("/tmp/x/assets"),
        render_root=Path("/tmp/x/render"),
        review_root=Path("/tmp/x/review"),
        artifact_root=Path("/tmp/x/artifacts"),
    )


def test_trusted_schema_classes_covers_artifact_identity_dataclasses() -> None:
    allowed = set(trusted_schema_classes())
    assert ArtifactIdentity in allowed
    assert ArtifactPaths in allowed


def test_checkpoint_serializer_round_trips_artifact_paths() -> None:
    serializer = checkpoint_serializer()
    original = _paths()

    payload = serializer.dumps_typed(original)
    restored = serializer.loads_typed(payload)

    assert type(restored) is ArtifactPaths
    assert restored == original
    assert type(restored.identity) is ArtifactIdentity
    assert restored.identity.candidate_id == "candidate-1"
