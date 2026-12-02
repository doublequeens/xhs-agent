"""Start a fresh candidate only from a freshly verified manual decision."""
from src.nodes.v4.revision import _invalidation_clears
from src.review.v4_decisions import route_after_human_review_v4, clear_human_review_route_context_v4
from src.visual_design.v4.revisions import _INVALIDATION
from src.schemas.v4.revision import RevisionInvalidationV4


def _verify_current_retained_sources(state, context):
    """Bind the retained current copy and Q0 to the verified route context."""
    from collections.abc import Mapping

    from src.nodes.v4.content import _validate_persisted_content
    from src.nodes.v4.semantic import route_after_semantic_qa
    from src.publishing.artifacts import build_content_lock
    from src.review.v4_decisions import _restore_route_context_inputs
    from src.schemas.content_lock import ContentLock
    from src.schemas.v4.content import ContentAtomSetV4, VisibleCopyProjectionV4, validate_persisted_contract
    from src.schemas.v4.semantic import SemanticContentModelV4, SemanticQAResultV4

    _, signed = _restore_route_context_inputs(context)
    current = {}
    for name, model, expected in (
        ('content_lock', ContentLock, signed.content_lock),
        ('content_atom_set', ContentAtomSetV4, signed.content_atom_set),
        ('semantic_content_model', SemanticContentModelV4, signed.semantic_content_model),
        ('semantic_qa_result', SemanticQAResultV4, signed.design_plan_qa.semantic_qa),
    ):
        try:
            current[name] = validate_persisted_contract(state.get(name), model)
        except Exception as error:
            raise ValueError(f'current retained {name} is missing or stale') from error
        if current[name] != expected:
            raise ValueError(f'current retained {name} differs from reviewed source')

    for alias, name, model in (
        ('content_lock_v4', 'content_lock', ContentLock),
        ('content_atom_set_v4', 'content_atom_set', ContentAtomSetV4),
        ('atom_set', 'content_atom_set', ContentAtomSetV4),
        ('semantic_content_model_v4', 'semantic_content_model', SemanticContentModelV4),
        ('semantic_model', 'semantic_content_model', SemanticContentModelV4),
        ('semantic_qa', 'semantic_qa_result', SemanticQAResultV4),
    ):
        if state.get(alias) is not None:
            try:
                checked_alias = validate_persisted_contract(state[alias], model)
            except Exception as error:
                raise ValueError(f'current retained {alias} is stale') from error
            if checked_alias != current[name]:
                raise ValueError(f'current retained {alias} differs from reviewed source')

    package = state.get('publish_package')
    if not isinstance(package, Mapping):
        raise ValueError('current retained publish_package is missing')
    atom_digest = current['content_atom_set'].canonical_sha256
    if package.get('content_atom_set_sha256') not in (None, atom_digest):
        raise ValueError('current package atom binding is stale')
    embedded_atoms = package.get('content_atom_set')
    if embedded_atoms is not None:
        try:
            embedded_atoms = validate_persisted_contract(embedded_atoms, ContentAtomSetV4)
        except Exception as error:
            raise ValueError('current embedded atom set is stale') from error
        if embedded_atoms != current['content_atom_set']:
            raise ValueError('current embedded atom set differs from reviewed source')
    try:
        rebuilt = build_content_lock({**package, 'content_atom_set_sha256': atom_digest})
        if rebuilt != signed.content_lock:
            raise ValueError('current package differs from reviewed copy')
        projection = state.get('visible_copy_projection')
        if projection is not None:
            projection = validate_persisted_contract(projection, VisibleCopyProjectionV4)
            _validate_persisted_content(package, projection, current['content_atom_set'])
        projection_alias = state.get('visible_copy_projection_v4')
        if projection_alias is not None:
            if projection is None or validate_persisted_contract(projection_alias, VisibleCopyProjectionV4) != projection:
                raise ValueError('current projection alias is stale')
        if route_after_semantic_qa(state) != 'visual_authoring':
            raise ValueError('current Q0 is stale')
        if state.get('copy_review_required_v4'):
            from src.nodes.v4.copy_review import verify_copy_approval
            verify_copy_approval(state)
    except Exception as error:
        raise ValueError('current retained copy or Q0 differs from reviewed source') from error


def manual_candidate_node(state):
    if state.get('manual_candidate_requested_v4') is not True:
        raise ValueError('manual candidate requires a fresh human decision')
    # Checkpoint decoding can leave nested strict contracts as raw mappings.
    # Rebuild them through their canonical validation boundary before routing.
    import warnings
    from src.review.v4_decisions import _revalidate_review_model
    from src.schemas.v4.review import HumanReviewRouteContextV4, HumanReviewRouteEvidenceV4
    with warnings.catch_warnings():
        warnings.simplefilter('ignore', UserWarning)
        context = _revalidate_review_model(state.get('human_review_route_context_v4'), HumanReviewRouteContextV4, 'route context')
        evidence = _revalidate_review_model(state.get('human_review_route_evidence_v4'), HumanReviewRouteEvidenceV4, 'route evidence')
    checked_state = {**state, 'human_review_route_context_v4': context, 'human_review_route_evidence_v4': evidence}
    if route_after_human_review_v4(checked_state) != 'revision':
        raise ValueError('manual candidate requires a verified revision decision')
    decision = context.decision
    if decision.action != 'REQUEST_REVISION':
        raise ValueError('manual candidate requires a verified revision decision')
    if (state.get('run_id'), state.get('candidate_id'), state.get('revision_id')) != (
        decision.run_id, decision.candidate_id, decision.revision_id
    ):
        raise ValueError('manual candidate decision identity is stale')
    _verify_current_retained_sources(state, context)
    history = tuple(state.get('revision_history_v4') or ())
    archive = tuple(state.get('manual_review_history_v4') or ()) + ({
        'candidate_id': decision.candidate_id, 'revision_history': history,
        'decision': decision, 'reference': context.reference,
    },)
    invalidation = RevisionInvalidationV4.create(invalidate_whole_set=True, rebuild_page_ids=(), downstream_contracts=_INVALIDATION['AUTHORING'])
    patch = _invalidation_clears(invalidation)
    patch.update(clear_human_review_route_context_v4())
    patch.update({
        'manual_review_history_v4': archive,
        'candidate_id': 'candidate-' + decision.canonical_sha256[:32],
        'revision_id': 'revision-1', 'revision': 1, 'parent_revision_id': None,
        'prior_revision_id': None, 'revision_history_v4': (), 'revision_request_v4': None,
        'human_review_revision_request_v4': None, 'revision_invalidation_v4': None,
        'normalized_failures_v4': None, 'manual_candidate_requested_v4': None,
        'revision_asset_source_v4': None, 'revision_grammar_source_v4': None,
        'artifact_paths_v4': None, 'carousel_narrative_v4': None,
        'previous_review_workspace_v4': None,
        'revision_aesthetic_feedback_v4': {'review_feedback': decision.rationale},
        'review_status': None, 'review_feedback': decision.rationale,
        'current_node': 'V4_MANUAL_CANDIDATE',
    })
    return patch
