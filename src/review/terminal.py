"""Noninteractive terminal-facing review preparation and response helpers."""
from collections.abc import Mapping

from src.nodes.v4 import copy_review
from src.schemas.v4.content import canonical_sha256_v4


def prepare_review(state, kind):
    if kind == 'v4_copy_review':
        return copy_review.read_copy_preview(state)
    if kind != 'v4_human_review':
        raise ValueError('unsupported review kind')
    from src.nodes.v4.human_review import _coerce_inputs, _coerce_workspace
    from src.review.v4_decisions import _workspace_source
    inputs = _coerce_inputs(state)
    workspace = _coerce_workspace(state, inputs)
    hashes, _ = _workspace_source(workspace, inputs)
    critique = inputs.visual_critique
    issues = [issue.evidence for page in critique.pages for issue in page.issues]
    issues.extend(issue.evidence for issue in critique.set_evaluation.issues)
    return {
        'preview_uri': (workspace.root / 'index.html').as_uri(),
        'binding': {'workspace_reference_sha256': workspace.reference.canonical_sha256,
                    'source_sha256': canonical_sha256_v4(hashes)},
        'aesthetic': {'passed': critique.passed, 'issues': issues},
    }


def build_resume_response(state, kind, answer, feedback, expected_binding):
    if answer not in ('YES', 'NO') or not isinstance(feedback, str) or (answer == 'NO' and not feedback.strip()):
        raise ValueError('review requires YES or NO with feedback')
    info = prepare_review(state, kind)
    if not isinstance(expected_binding, Mapping) or info['binding'] != expected_binding:
        raise ValueError('review preview binding is stale')
    if kind == 'v4_copy_review':
        return {'answer': answer, 'feedback': feedback, 'binding': info['binding']}
    if answer == 'NO':
        intent = {'action': 'REQUEST_REVISION', 'feedback': feedback}
    elif info['aesthetic']['passed']:
        intent = {'action': 'APPROVE'}
    else:
        intent = {'action': 'AESTHETIC_OVERRIDE', 'rationale': '明确接受预览中列出的审美问题并继续发布。'}
    return {'intent': intent, 'terminal_binding': info['binding']}
