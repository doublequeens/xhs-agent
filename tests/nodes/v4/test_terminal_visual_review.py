import pytest

from src.review.terminal import prepare_review, build_resume_response
from src.nodes.v4 import human_review
from src.review.v4_workspace import build_review_workspace
from tests.review.test_v4_workspace import _inputs
from tests.review.test_v4_decisions import _failed_inputs
from tests.nodes.v4.test_human_review import _state


def test_visual_terminal_preview_and_explicit_failed_q4_acceptance(tmp_path):
    inputs = _failed_inputs(tmp_path)
    workspace = build_review_workspace(inputs)
    state = _state(inputs, workspace)
    info = prepare_review(state, 'v4_human_review')
    assert info['preview_uri'].startswith('file://')
    assert info['aesthetic']['passed'] is False
    response = build_resume_response(state, 'v4_human_review', 'YES', '', info['binding'])
    assert response['intent']['action'] == 'AESTHETIC_OVERRIDE'
    assert response['intent']['rationale']
    with pytest.raises(ValueError):
        build_resume_response(state, 'v4_human_review', 'NO', ' ', info['binding'])


def test_visual_node_rechecks_terminal_binding_after_prompt(tmp_path, monkeypatch):
    inputs = _inputs(tmp_path)
    workspace = build_review_workspace(inputs)
    state = _state(inputs, workspace)
    response = build_resume_response(state, 'v4_human_review', 'YES', '',
                                     prepare_review(state, 'v4_human_review')['binding'])
    response['terminal_binding']['workspace_reference_sha256'] = '0' * 64
    monkeypatch.setattr(human_review, 'interrupt', lambda _: response)
    with pytest.raises(Exception, match='binding'):
        human_review.human_review_node(state)


def test_terminal_no_starts_fresh_candidate_after_budget_exhaustion(tmp_path, monkeypatch):
    from src.review.v4_decisions import _normalized_failures
    from src.schemas.v4.review import HumanReviewIntentV4
    from src.visual_design.v4.revisions import route_revision, append_revision_event
    from src.nodes.v4.manual_candidate import manual_candidate_node
    inputs = _failed_inputs(tmp_path)
    workspace = build_review_workspace(inputs)
    intent = HumanReviewIntentV4(action='REQUEST_REVISION', feedback='调整页面节奏')
    failures = _normalized_failures(intent, inputs, ())
    identity = inputs.artifact_paths.identity
    history = ()
    for number in (2, 3):
        request = route_revision(failures, history, candidate_id=identity.candidate_id,
                                 prior_revision_id=history[-1].revision_id if history else None,
                                 page_brief_set=inputs.page_brief_set, carousel_design_plan=inputs.carousel_design_plan)
        history += (append_revision_event(request, failures, candidate_id=identity.candidate_id,
                                         revision_id=f'revision-{number}', page_brief_set=inputs.page_brief_set,
                                         carousel_design_plan=inputs.carousel_design_plan),)
    state = {**_state(inputs, workspace), 'run_id': identity.run_id, 'candidate_id': identity.candidate_id,
             'revision_id': identity.revision_id, 'revision_history_v4': history,
             'content_lock': inputs.content_lock, 'content_atom_set': inputs.content_atom_set,
             'semantic_content_model': inputs.semantic_content_model, 'semantic_qa_result': inputs.design_plan_qa.semantic_qa}
    response = build_resume_response(state, 'v4_human_review', 'NO', '调整页面节奏',
                                     prepare_review(state, 'v4_human_review')['binding'])
    monkeypatch.setattr(human_review, 'interrupt', lambda _: response)
    patch = human_review.human_review_node(state, clock=lambda: '2026-08-27T00:00:00Z', decision_id_factory=lambda: 'manual-decision')
    next_state = {**state, **patch}
    transition = manual_candidate_node(next_state)
    assert transition['candidate_id'] != identity.candidate_id
    assert transition['revision_id'] == 'revision-1'
    assert transition['revision_history_v4'] == ()
    assert transition['manual_review_history_v4'][0]['revision_history'] == history
    assert transition['revision_aesthetic_feedback_v4']['review_feedback'] == '调整页面节奏'
    from src.nodes.v4.authoring import _authoring_revision_feedback, _request_payload
    payload = _request_payload(inputs.content_atom_set, inputs.content_lock, inputs.semantic_content_model,
                               feedback=_authoring_revision_feedback(transition))
    assert '调整页面节奏' in payload['prompt']
    assert transition['asset_manifest'] is None
    assert 'content_lock' not in transition


def test_visual_explicit_identical_retry_reuses_sealed_decision(tmp_path, monkeypatch):
    inputs = _inputs(tmp_path)
    workspace = build_review_workspace(inputs)
    state = _state(inputs, workspace)
    response = build_resume_response(state, 'v4_human_review', 'YES', '',
                                     prepare_review(state, 'v4_human_review')['binding'])
    monkeypatch.setattr(human_review, 'interrupt', lambda _: response)
    first = human_review.human_review_node(state, clock=lambda: '2026-08-27T00:00:00Z', decision_id_factory=lambda: 'first')
    second = human_review.human_review_node(state, clock=lambda: '2026-08-27T00:00:01Z', decision_id_factory=lambda: 'second')
    assert second['human_review_decision_reference_v4'] == first['human_review_decision_reference_v4']
    different = build_resume_response(state, 'v4_human_review', 'NO', '调整排版',
                                      prepare_review(state, 'v4_human_review')['binding'])
    monkeypatch.setattr(human_review, 'interrupt', lambda _: different)
    with pytest.raises(Exception):
        human_review.human_review_node(state)


def test_manual_candidate_survives_graph_checkpoint_serialization(tmp_path):
    from langgraph.checkpoint.memory import MemorySaver
    from langgraph.graph import END, START, StateGraph
    from langgraph.types import Command
    from src.nodes.v4.manual_candidate import manual_candidate_node
    from src.schemas.v4.agent_state import AgentStateV4
    inputs = _inputs(tmp_path)
    workspace = build_review_workspace(inputs)
    identity = inputs.artifact_paths.identity
    state = {'run_id': identity.run_id, 'candidate_id': identity.candidate_id, 'revision_id': identity.revision_id,
             'artifact_paths': inputs.artifact_paths, 'publish_package': inputs.content_lock.model_dump(mode='python'),
             'review_workspace_v4': workspace, 'review_workspace_reference_v4': workspace.reference,
             'carousel_design_plan_v4': inputs.carousel_design_plan, 'design_plan_qa_result_v4': inputs.design_plan_qa,
             'render_manifest_v4': inputs.render_manifest, 'render_qa_result_v4': inputs.render_qa,
             'visual_critique_v4': inputs.visual_critique, 'semantic_qa_result': inputs.design_plan_qa.semantic_qa}
    for name in ('content_lock', 'content_atom_set', 'semantic_content_model', 'carousel_narrative',
                 'page_brief_set', 'visual_direction_plan', 'asset_manifest', 'asset_resolution_result'):
        state[name] = getattr(inputs, name)
    builder = StateGraph(AgentStateV4)
    builder.add_node('human_review', human_review.human_review_node)
    builder.add_node('manual_candidate', manual_candidate_node)
    builder.add_edge(START, 'human_review')
    builder.add_edge('human_review', 'manual_candidate')
    builder.add_edge('manual_candidate', END)
    graph = builder.compile(checkpointer=MemorySaver())
    config = {'configurable': {'thread_id': 'visual-test'}}
    graph.invoke(state, config)
    waiting = graph.get_state(config).values
    info = prepare_review(waiting, 'v4_human_review')
    response = build_resume_response(waiting, 'v4_human_review', 'NO', '调整页面节奏', info['binding'])
    result = graph.invoke(Command(resume=response), config)
    assert result['candidate_id'] != identity.candidate_id
    assert result['revision_id'] == 'revision-1'


def test_visual_no_accepts_single_character_feedback():
    from src.schemas.v4.review import HumanReviewIntentV4
    assert HumanReviewIntentV4(action='REQUEST_REVISION', feedback='改').feedback == '改'


@pytest.mark.parametrize('drift', ['none', 'revision_id', 'publish_package', 'content_lock',
                                   'content_atom_set', 'semantic_content_model', 'semantic_qa_result',
                                   'content_lock_v4', 'semantic_model'])
def test_manual_candidate_rejects_current_source_drift_after_checkpoint(tmp_path, monkeypatch, drift):
    from langgraph.checkpoint.memory import MemorySaver
    from langgraph.graph import END, START, StateGraph
    from src.nodes.v4.manual_candidate import manual_candidate_node
    from src.schemas.v4.agent_state import AgentStateV4
    inputs = _inputs(tmp_path)
    workspace = build_review_workspace(inputs)
    identity = inputs.artifact_paths.identity
    state = {**_state(inputs, workspace), 'run_id': identity.run_id, 'candidate_id': identity.candidate_id,
             'revision_id': identity.revision_id, 'content_lock': inputs.content_lock,
             'content_atom_set': inputs.content_atom_set, 'semantic_content_model': inputs.semantic_content_model,
             'semantic_qa_result': inputs.design_plan_qa.semantic_qa}
    response = build_resume_response(state, 'v4_human_review', 'NO', '调整页面',
                                     prepare_review(state, 'v4_human_review')['binding'])
    monkeypatch.setattr(human_review, 'interrupt', lambda _: response)
    patch = human_review.human_review_node(state, clock=lambda: '2026-08-27T00:00:00Z',
                                          decision_id_factory=lambda: 'drift-decision')
    initial = {**state, **patch}
    builder = StateGraph(AgentStateV4)
    builder.add_node('manual_candidate', manual_candidate_node)
    builder.add_edge(START, 'manual_candidate')
    builder.add_edge('manual_candidate', END)
    graph = builder.compile(checkpointer=MemorySaver(), interrupt_before=['manual_candidate'])
    config = {'configurable': {'thread_id': 'drift-test'}}
    graph.invoke(initial, config)
    snapshot = graph.get_state(config)
    assert snapshot.next == ('manual_candidate',)
    if drift == 'none':
        result = graph.invoke(None, config)
        assert result['candidate_id'] != identity.candidate_id
        return
    if drift == 'revision_id':
        changed = 'revision-999'
    elif drift == 'publish_package':
        changed = {**state['publish_package'], 'title': '未经审核的标题'}
    elif drift in ('content_lock', 'content_lock_v4'):
        changed = state['content_lock'].model_copy(update={'title': '未经审核的标题'})
    elif drift == 'semantic_model':
        changed = state['semantic_content_model'].model_copy(update={'canonical_sha256': '0' * 64})
    else:
        changed = state[drift].model_copy(update={'canonical_sha256': '0' * 64})
    graph.update_state(config, {drift: changed})
    with pytest.raises(ValueError, match='stale|drift|current|requires'):
        graph.invoke(None, config)
