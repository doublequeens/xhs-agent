"""Local-only export and memory persistence for approved editorial runs."""

from __future__ import annotations

import ctypes
import errno
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import tempfile
from dataclasses import asdict
from collections.abc import Mapping
from typing import Any

from src.domain.policy_guard import find_policy_violations
from src.run_registry import EDITORIAL_VERSION
from memory.memory_manager import XHSMemoryManager
from memory.models import ContentRecord
from src.visual_runtime.artifact_identity import read_verified_artifact_snapshot

PUBLISH_ROOT = Path(__file__).resolve().parents[2] / "outputs" / "publish" / "editorial"


def verified_artifacts(state, stage):
    from src.editorial.production_review import verified_artifacts as verify

    return verify(state, stage)


def _jsonable(value):
    if hasattr(value, "model_dump"):
        return _jsonable(value.model_dump(mode="json"))
    if isinstance(value, Mapping):
        return {str(k): _jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(v) for v in value]
    if isinstance(value, Path):
        return str(value)
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    raise ValueError(f"non-serializable editorial evidence: {type(value).__name__}")


def _bytes(value):
    return (
        json.dumps(
            _jsonable(value),
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        )
        + "\n"
    ).encode()


def _field(value, key, default=None):
    return (
        value.get(key, default)
        if isinstance(value, Mapping)
        else getattr(value, key, default)
    )


def editorial_policy_issues(copy_bundle):
    """Report policy violations in the edited title and each on-image text item."""
    bundle = _jsonable(copy_bundle)
    if not isinstance(bundle, dict) or not isinstance(bundle.get("draft"), dict):
        raise ValueError("editorial draft is required for policy validation")
    draft = bundle["draft"]
    title = draft.get("publish_title")
    pages = draft.get("pages")
    if not isinstance(title, str) or not isinstance(pages, list) or not pages:
        raise ValueError("editorial title and pages are required for policy validation")
    findings = []

    def inspect(text, location, page_id=None, element_id=None):
        if not isinstance(text, str):
            raise ValueError(f"policy text missing at {location}")
        for issue in find_policy_violations(text):
            findings.append(
                {
                    **issue.model_dump(mode="json"),
                    "location": location,
                    "page_id": page_id,
                    "element_id": element_id,
                }
            )

    inspect(title, "publish_title")
    for page in pages:
        if (
            not isinstance(page, dict)
            or not isinstance(page.get("id"), str)
            or not isinstance(page.get("items"), list)
        ):
            raise ValueError("invalid editorial page for policy validation")
        for item in page["items"]:
            if not isinstance(item, dict) or not isinstance(item.get("id"), str):
                raise ValueError("invalid editorial item for policy validation")
            inspect(
                item.get("text"),
                f"pages/{page['id']}/items/{item['id']}",
                page["id"],
                item["id"],
            )
    return findings


def _package_policy_issues(package):
    findings = []
    for key in ("title", "cover_copy", "content"):
        value = package.get(key)
        if not isinstance(value, str):
            raise ValueError(f"publish_package.{key} is required for policy validation")
        findings.extend(find_policy_violations(value))
    hashtags = package.get("hashtags")
    if not isinstance(hashtags, list) or any(
        not isinstance(tag, str) for tag in hashtags
    ):
        raise ValueError("publish_package.hashtags must be a list of strings")
    for tag in hashtags:
        findings.extend(find_policy_violations(tag))
    return findings


def _inputs(state):
    audit = _field(state.get("r2_output"), "compliance_audit")
    status = _field(audit, "compliance_status")
    if (
        status not in ("fully_compliant", "compliant_with_minor_edits")
        or _field(audit, "block_publish") is not False
        or _field(audit, "required_fixes", [])
        or _field(audit, "unresolved_claims", [])
    ):
        raise ValueError("R2 compliance does not permit editorial export")
    if state.get("workflow_version") != EDITORIAL_VERSION:
        raise ValueError("editorial workflow_version mismatch")
    run_id = state.get("run_id")
    if not isinstance(run_id, str) or not re.fullmatch(
        r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}", run_id
    ):
        raise ValueError("safe run_id is required")
    package = _jsonable(state.get("publish_package"))
    copy = _jsonable(state.get("editorial_copy"))
    layout = _jsonable(state.get("editorial_layout"))
    result = _jsonable(state.get("editorial_result"))
    if not all(isinstance(x, dict) for x in (package, copy, layout, result)):
        raise ValueError("editorial package and reviewed artifacts are required")
    if _package_policy_issues(package) or editorial_policy_issues(copy):
        raise ValueError("editorial content policy validation failed")
    for label, bundle in (("layout", layout), ("final", result)):
        if bundle.get("status") != "ready" or bundle.get("qa", {}).get("issues"):
            raise ValueError(f"{label} has unresolved automatic QA")
    draft = copy.get("draft", {})
    pages = layout.get("spec", {}).get("pages", [])
    draft_pages = draft.get("pages", [])
    ids = [p.get("id") for p in pages]
    if (
        not ids
        or ids != [p.get("id") for p in draft_pages]
        or len(set(ids)) != len(ids)
        or any(
            not isinstance(i, str)
            or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}", i)
            for i in ids
        )
    ):
        raise ValueError(
            "approved page IDs are missing, unsafe, duplicated, or reordered"
        )
    title = draft.get("publish_title")
    covers = [
        x.get("text")
        for x in draft_pages[0].get("items", [])
        if x.get("kind") == "title"
    ]
    if (
        not isinstance(title, str)
        or not title.strip()
        or len(covers) != 1
        or not isinstance(covers[0], str)
        or not covers[0].strip()
    ):
        raise ValueError("edited title and cover are required")
    approvals = {
        stage: verified_artifacts(state, stage) for stage in ("copy", "layout", "final")
    }
    evidence = {
        stage: {"binding": item["binding"], "files": item["files"]}
        for stage, item in approvals.items()
    }
    final = approvals["final"]
    names = [f"pages/{i}.png" for i in ids] + ["contact-sheet.png"]
    if any(name not in final["files"] for name in names):
        raise ValueError(
            "approved final artifacts missing required page or contact sheet"
        )
    root = Path(final["root"])
    if not root.is_absolute():
        raise ValueError("review artifact root must be absolute")
    data = {
        name: read_verified_artifact_snapshot(
            root / name, final["files"][name], containment_root=root
        ).raw
        for name in names
    }
    manifest = {
        "version": "editorial-local-export-1",
        "workflow_version": EDITORIAL_VERSION,
        "engine": "editorial_carousel",
        "run_id": run_id,
        "original_package": package,
        "edited_title": title,
        "edited_cover": covers[0],
        "page_order": ids,
        "editorial_copy": copy,
        "editorial_layout": layout,
        "editorial_result": result,
        "r2_output": _jsonable(state["r2_output"]),
        "approvals": _jsonable(state["editorial_approvals"]),
        "review_evidence": evidence,
        "files": {name: hashlib.sha256(raw).hexdigest() for name, raw in data.items()},
    }
    return manifest, data


def _rename_exclusive(source, dest):
    """Atomically publish a directory without ever replacing an existing one."""
    libc = ctypes.CDLL(None, use_errno=True)
    if hasattr(libc, "renamex_np"):
        fn = libc.renamex_np
        result = fn(os.fsencode(source), os.fsencode(dest), 4)  # RENAME_EXCL
    elif hasattr(libc, "renameat2"):
        fn = libc.renameat2
        result = fn(
            -100, os.fsencode(source), -100, os.fsencode(dest), 1
        )  # RENAME_NOREPLACE
    else:
        raise RuntimeError("atomic no-replace directory rename unavailable")
    if result:
        code = ctypes.get_errno()
        raise OSError(code, os.strerror(code), str(dest))


def _verify_export(directory, expected):
    for name, data in expected.items():
        digest = hashlib.sha256(data).hexdigest()
        read_verified_artifact_snapshot(
            directory / name, digest, containment_root=directory
        )
    actual = {
        str(p.relative_to(directory)) for p in directory.rglob("*") if p.is_file()
    }
    if actual != set(expected):
        raise ValueError("existing editorial export contains unexpected files")


def _export_verified(manifest, data, *, output_root=None):
    manifest_bytes = _bytes(manifest)
    subject = hashlib.sha256(manifest_bytes).hexdigest()
    root = Path(output_root) if output_root is not None else PUBLISH_ROOT
    root.mkdir(parents=True, exist_ok=True)
    destination = root / (manifest["run_id"] + "-" + subject)
    expected = {**data, "manifest.json": manifest_bytes}
    if destination.exists():
        _verify_export(destination, expected)
        return destination
    staging = Path(tempfile.mkdtemp(prefix=".editorial-", dir=root))
    try:
        for name, content in expected.items():
            target = staging / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(content)
        try:
            _rename_exclusive(staging, destination)
        except OSError as exc:
            if exc.errno not in (errno.EEXIST, errno.ENOTEMPTY):
                raise
            _verify_export(destination, expected)
        _verify_export(destination, expected)
    finally:
        if staging.exists():
            shutil.rmtree(staging)
    return destination


def export_editorial(state, *, output_root=None):
    """Export reviewed byte snapshots atomically; a retry verifies the existing bundle."""
    manifest, data = _inputs(state)
    return _export_verified(manifest, data, output_root=output_root)


def write_editorial_node(state, *, database_factory=None):
    """Serialize concurrent writers for a run and persist its approved subject."""
    run_id = state.get("run_id")
    if not isinstance(run_id, str) or not re.fullmatch(
        r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}", run_id
    ):
        raise ValueError("safe run_id is required")
    PUBLISH_ROOT.mkdir(parents=True, exist_ok=True)
    lock_dir = PUBLISH_ROOT / ".locks"
    lock_dir.mkdir(exist_ok=True)
    fd = os.open(
        lock_dir / (run_id + ".lock"), os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600
    )
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        return _write_editorial_locked(state, database_factory=database_factory)
    finally:
        os.close(fd)


def _write_editorial_locked(state, *, database_factory=None):
    manifest, data = _inputs(state)
    created = state.get("run_started_at") or state.get("created_at")
    if not isinstance(created, str) or not created:
        raise ValueError(
            "stable run_started_at or created_at required for memory persistence"
        )
    output = _export_verified(manifest, data)
    # Reverify after export to reject changes between the two reads.
    after, _ = _inputs(state)
    if _bytes(after) != _bytes(manifest):
        raise ValueError("reviewed evidence changed during export")
    package = manifest["original_package"]
    topic = package.get("topic")
    if not isinstance(topic, str) or not topic:
        raise ValueError("publish_package.topic is required")
    identity = "editorial_" + hashlib.sha256(_bytes(manifest)).hexdigest()
    images = [
        str(output / "pages" / (page_id + ".png")) for page_id in manifest["page_order"]
    ]
    embedding = " ".join(
        str(v)
        for v in (
            topic,
            package.get("angle", ""),
            package.get("target_group", ""),
            package.get("core_pain", ""),
            manifest["edited_title"],
            " ".join(package.get("hashtags", [])),
        )
        if v
    )
    domain = _jsonable(state.get("domain_context") or {})
    if not isinstance(domain, dict):
        domain = {}
    if state.get("trends") and package.get("topic_id"):
        from src.domain.topic_metadata import get_topic_metadata

        domain = {
            **domain,
            **get_topic_metadata(list(state["trends"]), package["topic_id"]),
        }
    if any(
        not domain.get(key)
        for key in (
            "domain",
            "subdomain",
            "content_intent",
            "profile_version",
            "risk_level",
        )
    ):
        raise ValueError(
            "complete domain and topic metadata are required for memory persistence"
        )
    record = ContentRecord(
        content_id=identity,
        created_at=created,
        status="reviewed",
        topic=topic,
        topic_id=package.get("topic_id"),
        angle_id=package.get("angle_id"),
        angle=package.get("angle"),
        domain=domain.get("domain"),
        subdomain=domain.get("subdomain"),
        content_intent=domain.get("content_intent"),
        profile_version=domain.get("profile_version"),
        risk_level=domain.get("risk_level"),
        target_group=package.get("target_group"),
        core_pain=package.get("core_pain"),
        title=manifest["edited_title"],
        cover_copy=manifest["edited_cover"],
        content=package.get("content"),
        hashtags=package.get("hashtags", []),
        content_format=package.get("content_format", "educational_cards"),
        card_count=len(images),
        page_count=len(images),
        image_paths=images,
        compliance_status=_field(
            _field(state["r2_output"], "compliance_audit"), "compliance_status"
        ),
        embedding_text=embedding,
        metadata={
            "workflow_version": EDITORIAL_VERSION,
            "engine": "editorial_carousel",
            "manifest_path": str(output / "manifest.json"),
            "manifest_sha256": hashlib.sha256(_bytes(manifest)).hexdigest(),
            "review_bindings": manifest["approvals"],
        },
    )
    database = (
        database_factory()
        if database_factory
        else XHSMemoryManager("data/xhs_memory.db")
    )
    database.init_db("memory/schema.sql")
    database.save_generated_content_if_absent(record)
    expected = asdict(record)
    lifecycle = {"status", "reviewed_at", "published_at", "post_id", "url"}

    def verify_row():
        stored = database.get_content_by_id(identity)
        if stored is None or any(
            stored.get(k) != v for k, v in expected.items() if k not in lifecycle
        ):
            raise RuntimeError(
                "conflicting or unverifiable structured content: "
                + str(
                    [
                        k
                        for k, v in expected.items()
                        if k not in lifecycle
                        and stored is not None
                        and stored.get(k) != v
                    ]
                )
            )

    verify_row()
    try:
        vector = database._create_vector_memory()
        metadata = database._build_vector_metadata(expected)
        immutable = set(metadata) - {"status", "published_at", "performance_level"}

        def verify_vector():
            found = vector.collection.get(
                ids=[identity], include=["documents", "metadatas"]
            )
            if not found["ids"]:
                return False
            if (
                len(found["ids"]) != 1
                or found["documents"][0] != embedding
                or any(
                    (found["metadatas"][0] or {}).get(k) != metadata[k]
                    for k in immutable
                )
            ):
                raise RuntimeError("conflicting vector content")
            return True

        if not verify_vector():
            vector.add_content_if_absent(
                content_id=identity, embedding_text=embedding, metadata=metadata
            )
        if not verify_vector():
            raise RuntimeError("vector write could not be confirmed")
        verify_row()
    except Exception as exc:
        try:
            database.log_event(
                "editorial_vector_recovery_pending",
                identity,
                {"error_type": type(exc).__name__},
            )
        except Exception as evidence_error:
            exc.add_note(f"failed to record recovery evidence: {evidence_error}")
        raise RuntimeError(
            "editorial vector persistence or verification failed"
        ) from exc
    return {
        "data_writed": True,
        "current_node": "CONTENT_WRITER",
        "editorial_export_path": str(output),
        "editorial_content_id": identity,
    }
