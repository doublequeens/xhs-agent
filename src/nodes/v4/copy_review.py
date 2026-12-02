"""Copy review evidence and the pre-visual interrupt boundary."""
from __future__ import annotations

import hashlib
import html
import json
from collections.abc import Mapping

from langgraph.types import interrupt

from src.asset_resolver.v4 import DEFAULT_V4_ASSET_ROOT
from src.schemas.v4.content import canonical_json_v4, canonical_sha256_v4
from src.visual_runtime.artifact_identity import (
    ArtifactIdentity, ArtifactBindingError, _atomic_write_at, _lease_context, _open_absolute_directory,
    ensure_artifact_paths, read_verified_artifact_snapshot, resolve_artifact_paths,
    revalidate_artifact_paths,
)

COPY_REVIEW_ROOT = DEFAULT_V4_ASSET_ROOT


def _subject(state):
    package = state.get('publish_package')
    if not isinstance(package, Mapping):
        raise ValueError('copy review requires publish_package')
    result = {key: package.get(key) for key in ('title', 'cover_copy', 'content', 'hashtags')}
    if any(not isinstance(result[k], str) or not result[k].strip() for k in ('title', 'cover_copy', 'content')):
        raise ValueError('copy review requires complete visible copy')
    if not isinstance(result['hashtags'], list) or any(not isinstance(x, str) for x in result['hashtags']):
        raise ValueError('copy review requires hashtags as a list of strings')
    return result


def _paths(state, *, create=False):
    identity = ArtifactIdentity(state['run_id'], state['candidate_id'], state['revision_id'])
    paths = resolve_artifact_paths(COPY_REVIEW_ROOT, identity)
    return ensure_artifact_paths(paths) if create else revalidate_artifact_paths(paths)


def _bytes(subject):
    labels = {'title': '标题', 'cover_copy': '封面文案', 'content': '正文', 'hashtags': '话题'}
    body = ''.join('<section><h2>' + labels[key] + '</h2><pre>' +
                   html.escape(' '.join(value) if isinstance(value, list) else value) +
                   '</pre></section>' for key, value in subject.items())
    return ('<!doctype html><meta charset="utf-8">'
            '<meta http-equiv="Content-Security-Policy" content="default-src \'none\'; style-src \'unsafe-inline\'">'
            '<title>文案预览</title><style>body{max-width:48rem;margin:2rem auto;padding:0 1rem}'
            'pre{white-space:pre-wrap;overflow-wrap:anywhere;font:inherit}</style>' + body).encode('utf-8')


def _binding(state):
    subject = _subject(state)
    raw = _bytes(subject)
    review_round = state.get('copy_review_round_v4') or 0
    if type(review_round) is not int or review_round < 0:
        raise ValueError('invalid copy review round')
    return {'run_id': state['run_id'], 'candidate_id': state['candidate_id'], 'revision_id': state['revision_id'],
            'subject_sha256': canonical_sha256_v4(subject), 'preview_sha256': hashlib.sha256(raw).hexdigest(), 'round': review_round}


def _name(binding, suffix):
    return 'copy-' + str(binding['round']) + '-' + binding['subject_sha256'] + suffix


def _write_once(paths, name, raw):
    revalidate_artifact_paths(paths)
    lease = _open_absolute_directory(paths.artifact_root, create=True)
    with _lease_context(lease):
        try:
            _atomic_write_at(lease.fd, (name,), raw)
        except ArtifactBindingError as error:
            if not isinstance(error.__cause__, FileExistsError):
                raise
            # Retrying identical evidence is safe; any conflict fails closed.
            existing = read_verified_artifact_snapshot(paths.artifact_root / name, None,
                                                       containment_root=paths.artifact_root)
            if existing.raw != raw:
                raise ValueError('copy review evidence conflicts with existing record')
        lease.assert_intact()


def materialize_copy_preview(state):
    paths = _paths(state, create=True)
    binding = _binding(state)
    _write_once(paths, _name(binding, '.html'), _bytes(_subject(state)))
    return {'binding': binding, 'preview_uri': (paths.artifact_root / _name(binding, '.html')).as_uri(), 'aesthetic': None}


def read_copy_preview(state):
    paths = _paths(state)
    binding = _binding(state)
    target = paths.artifact_root / _name(binding, '.html')
    try:
        read_verified_artifact_snapshot(target, binding['preview_sha256'], containment_root=paths.artifact_root)
    except ArtifactBindingError as error:
        raise ValueError('copy preview is missing or stale') from error
    return {'binding': binding, 'preview_uri': target.as_uri(), 'aesthetic': None}


def apply_copy_response(state, response):
    info = read_copy_preview(state)
    if not isinstance(response, Mapping) or response.get('binding') != info['binding']:
        raise ValueError('copy review binding is stale')
    answer, feedback = response.get('answer'), response.get('feedback')
    if answer not in ('YES', 'NO') or not isinstance(feedback, str) or (answer == 'NO' and not feedback.strip()):
        raise ValueError('copy review requires YES or NO with feedback')
    decision = {'kind': 'v4_copy_review', 'run_id': state['run_id'], 'candidate_id': state['candidate_id'],
                'revision_id': state['revision_id'], 'binding': info['binding'], 'answer': answer, 'feedback': feedback}
    raw = canonical_json_v4(decision).encode('utf-8')
    paths = _paths(state)
    _write_once(paths, _name(info['binding'], '.decision.json'), raw)
    record = {**decision, 'decision_sha256': hashlib.sha256(raw).hexdigest()}
    return {'copy_review_decision_v4': record, 'copy_review_route_v4': 'content_atomizer' if answer == 'YES' else 'copy_reviser',
            'copy_review_feedback_v4': feedback if answer == 'NO' else None,
            'copy_review_approval_v4': record if answer == 'YES' else None,
            'copy_review_round_v4': info['binding']['round'] + (answer == 'NO')}


def verify_copy_decision(state, approval, expected_answer):
    if not isinstance(approval, Mapping) or approval.get('answer') != expected_answer:
        raise ValueError('copy decision missing')
    # Approval may belong to a prior visual candidate; reconstruct its own identity.
    original = {**state, **{k: approval.get(k) for k in ('run_id', 'candidate_id', 'revision_id')},
                'copy_review_round_v4': approval.get('binding', {}).get('round')}
    info = read_copy_preview(original)
    if approval.get('binding') != info['binding'] or state.get('run_id') != approval.get('run_id'):
        raise ValueError('copy approval is stale')
    decision = {k: approval[k] for k in ('kind', 'run_id', 'candidate_id', 'revision_id', 'binding', 'answer', 'feedback')}
    raw = canonical_json_v4(decision).encode('utf-8')
    paths = _paths(original)
    read_verified_artifact_snapshot(paths.artifact_root / _name(info['binding'], '.decision.json'),
                                    approval.get('decision_sha256'), containment_root=paths.artifact_root)
    if hashlib.sha256(raw).hexdigest() != approval.get('decision_sha256'):
        raise ValueError('copy decision is stale')
    return approval['decision_sha256']


def verify_copy_approval(state):
    return verify_copy_decision(state, state.get('copy_review_approval_v4'), 'YES')


def copy_review_node(state):
    materialize_copy_preview(state)
    response = interrupt({'kind': 'v4_copy_review'})
    return {'copy_review_required_v4': True, **apply_copy_response(state, response)}
