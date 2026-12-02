from src.nodes.v4.revision import revision_node
from src.schemas.v4.revision import FailureFingerprintV4, NormalizedFailureV4


def _failure(code, node):
    return NormalizedFailureV4.from_fingerprint(FailureFingerprintV4.create(
        node=node, page_id='page-1', failure_code=code,
        affected_fragment_ids=(), geometry_region=None,
    ))


def test_feedback_includes_exact_failure_identity():
    from src.nodes.v4.revision_feedback import revision_feedback
    from src.schemas.v4.revision import RevisionEventV4
    failure = NormalizedFailureV4.from_fingerprint(FailureFingerprintV4.create(
        node='V4_RENDER_QA', page_id='page-1', failure_code='RENDER_OVERFLOW',
        affected_fragment_ids=('frag-1',), geometry_region='body'))
    event = RevisionEventV4.create(candidate_id='candidate-1', revision_id='revision-2',
        prior_revision_id=None, fingerprints=(failure.fingerprint,), target_layer='LAYOUT',
        affected_pages=('page-1',), operation='REFLOW')
    feedback = revision_feedback((event,))
    assert feedback['failed_checks'][0]['failures'] == ({'node': 'V4_RENDER_QA', 'page_id': 'page-1', 'failure_code': 'RENDER_OVERFLOW', 'affected_fragment_ids': ('frag-1',), 'geometry_region': 'body'},)
    assert feedback['failed_checks'][0]['operation'] == 'REFLOW'

    assert revision_feedback((event.model_dump(mode="json"),)) == feedback
