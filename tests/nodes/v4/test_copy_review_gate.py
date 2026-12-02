import pytest

from src.review import terminal
from src.nodes.v4 import copy_review


@pytest.fixture
def state(tmp_path, monkeypatch):
    monkeypatch.setattr(copy_review, 'COPY_REVIEW_ROOT', tmp_path / 'artifacts')
    return {'run_id': 'run-1', 'candidate_id': 'candidate-1', 'revision_id': 'revision-1',
            'run_mode': 'production', 'copy_review_required_v4': True,
            'publish_package': {'title': '标题', 'cover_copy': '封面', 'content': '正文', 'hashtags': ['护肤']}}


def test_copy_preview_and_explicit_approval_are_bound_to_exact_copy(state):
    preview = copy_review.materialize_copy_preview(state)
    info = terminal.prepare_review(state, 'v4_copy_review')
    assert info['preview_uri'].startswith('file://')
    assert info['binding'] == preview['binding']
    response = terminal.build_resume_response(state, 'v4_copy_review', 'YES', '', info['binding'])
    approval = copy_review.apply_copy_response(state, response)
    assert copy_review.verify_copy_approval({**state, **approval})
    changed = {**state, **approval, 'publish_package': {**state['publish_package'], 'content': '改动'}}
    with pytest.raises(ValueError):
        copy_review.verify_copy_approval(changed)


def test_copy_review_rejects_stale_preview_and_empty_no_feedback(state):
    copy_review.materialize_copy_preview(state)
    info = terminal.prepare_review(state, 'v4_copy_review')
    with pytest.raises(ValueError):
        terminal.build_resume_response(state, 'v4_copy_review', 'NO', ' ', info['binding'])
    changed = {**state, 'publish_package': {**state['publish_package'], 'title': '改动'}}
    with pytest.raises(ValueError):
        terminal.build_resume_response(changed, 'v4_copy_review', 'YES', '', info['binding'])


def test_copy_no_revises_and_enters_r2_with_feedback(state, monkeypatch):
    from src.nodes.v4 import copy_reviser
    copy_review.materialize_copy_preview(state)
    binding = terminal.prepare_review(state, 'v4_copy_review')['binding']
    response = terminal.build_resume_response(state, 'v4_copy_review', 'NO', '强调保湿', binding)
    reviewed = {**state, **copy_review.apply_copy_response(state, response)}
    messages_seen = []
    class Model:
        def execute(self, messages):
            messages_seen.extend(messages)
            return {'title': '新标题', 'cover_copy': '新封面', 'content': '强调保湿的正文', 'hashtags': ['护肤']}
    monkeypatch.setattr(copy_reviser, 'get_model', lambda *_: Model())
    updated = copy_reviser.copy_reviser_node(reviewed)
    assert '强调保湿' in str(messages_seen)
    assert updated['r2_input_v4']['content'] == '强调保湿的正文'
    assert updated['r2_input_v4']['hashtags'] == ['护肤']
    assert updated['content_atom_set'] is None


def test_production_graph_routes_assembler_through_copy_review():
    from src.graph_v4 import create_graph_v4
    from langgraph.checkpoint.memory import MemorySaver
    graph = create_graph_v4(checkpointer=MemorySaver()).get_graph()
    edges = {(edge.source, edge.target) for edge in graph.edges}
    assert ('assembler', 'copy_review') in edges
    assert ('copy_review', 'content_atomizer') in edges
    assert ('copy_review', 'copy_reviser') in edges
    assert ('copy_reviser', 'r2_compliance') in edges
    # Shadow evaluations retain their graph-free visual entry path.
    assert ('assembler', 'content_atomizer') in edges


def test_required_copy_approval_blocks_atomization(state):
    from src.nodes.v4.content import content_atomizer_node
    with pytest.raises(ValueError, match='copy'):
        content_atomizer_node(state)


def test_same_copy_after_no_has_new_review_round(state):
    copy_review.materialize_copy_preview(state)
    first = terminal.prepare_review(state, 'v4_copy_review')
    rejected = copy_review.apply_copy_response(state, terminal.build_resume_response(
        state, 'v4_copy_review', 'NO', '请保留原文', first['binding']))
    revised = {**state, **rejected}
    copy_review.materialize_copy_preview(revised)
    second = terminal.prepare_review(revised, 'v4_copy_review')
    assert second['binding'] != first['binding']
    approved = copy_review.apply_copy_response(revised, terminal.build_resume_response(
        revised, 'v4_copy_review', 'YES', '', second['binding']))
    assert copy_review.verify_copy_approval({**revised, **approved})


def test_revised_hashtags_survive_assembler(monkeypatch):
    from types import SimpleNamespace
    from src.nodes import node_o_assembler
    from tests.nodes.test_publish_metadata import _assembler_state
    state = _assembler_state(focus_keyword='', focus_keyword_cli_present=False)
    state['copy_revised_hashtags_v4'] = ['#用户要求']
    monkeypatch.setattr(node_o_assembler, 'get_model', lambda: SimpleNamespace(
        execute=lambda _: {'images': [], 'hashtags': ['#旧话题'], 'notes': []}))
    result = node_o_assembler.assembler_node(state)
    assert result['publish_package']['hashtags'] == ['#用户要求']


def test_visible_copy_invalidation_clears_copy_approval():
    from src.nodes.v4.content import invalidate_visible_copy_artifacts
    assert invalidate_visible_copy_artifacts()['copy_review_approval_v4'] is None


def test_copy_review_interrupt_checkpoint_and_resume(state):
    from langgraph.checkpoint.memory import MemorySaver
    from langgraph.graph import END, START, StateGraph
    from langgraph.types import Command
    from src.schemas.v4.agent_state import AgentStateV4
    builder = StateGraph(AgentStateV4)
    builder.add_node('copy_review', copy_review.copy_review_node)
    builder.add_edge(START, 'copy_review')
    builder.add_edge('copy_review', END)
    graph = builder.compile(checkpointer=MemorySaver())
    config = {'configurable': {'thread_id': 'copy-test'}}
    graph.invoke(state, config)
    snapshot = graph.get_state(config)
    assert snapshot.next == ('copy_review',)
    preview = terminal.prepare_review(snapshot.values, 'v4_copy_review')
    response = terminal.build_resume_response(snapshot.values, 'v4_copy_review', 'YES', '', preview['binding'])
    result = graph.invoke(Command(resume=response), config)
    assert copy_review.verify_copy_approval(result)


def test_tampered_copy_preview_is_not_repaired_on_resume(state):
    from pathlib import Path
    from urllib.parse import unquote, urlparse
    info = copy_review.materialize_copy_preview(state)
    path = Path(unquote(urlparse(info['preview_uri']).path))
    path.write_text('tampered', encoding='utf-8')
    with pytest.raises(Exception):
        terminal.prepare_review(state, 'v4_copy_review')
    with pytest.raises(Exception):
        copy_review.materialize_copy_preview(state)
    assert path.read_text(encoding='utf-8') == 'tampered'


def test_hashtag_stage_preserves_r2_approved_copy_after_revision(monkeypatch):
    from types import SimpleNamespace
    from src.nodes import node_k_hashtag_seo
    from tests.nodes.test_publish_metadata import _assembler_state
    original = _assembler_state(focus_keyword='', focus_keyword_cli_present=False)['final_content']
    state = {'decision_output': SimpleNamespace(normalized_input=SimpleNamespace(hashtag_input=original)),
             'r2_output': SimpleNamespace(content_snapshot=SimpleNamespace(
                 revised_title='R2标题', revised_md='R2正文', best_cover_copy='R2封面')),
             'copy_revised_hashtags_v4': ['#用户要求']}
    monkeypatch.setattr(node_k_hashtag_seo, 'get_model', lambda: SimpleNamespace(execute=lambda _: {'hashtags': ['#生成']}))
    monkeypatch.setattr(node_k_hashtag_seo, 'compose_prompt_for_state', lambda *_: 'test')
    result = node_k_hashtag_seo.hashtag_node(state)
    assert result['final_content'].final_title == 'R2标题'
    assert result['final_content'].final_md == 'R2正文'
    assert result['final_content'].best_cover_copy == 'R2封面'


def test_gemini_copy_revision_uses_timeout_guard(monkeypatch):
    from types import SimpleNamespace
    from src.nodes.v4 import copy_reviser
    from src.models.gemini_model import GeminiModel
    model = GeminiModel.__new__(GeminiModel)
    model.get_chat_model = lambda: 'chat'
    calls = []
    monkeypatch.setattr(copy_reviser, 'invoke_with_hard_timeout', lambda chat, messages, **kwargs:
                        calls.append((chat, kwargs)) or SimpleNamespace(content='{"title":"标题","cover_copy":"封面","content":"正文","hashtags":[]}'))
    result = copy_reviser._execute_revision(model, [])
    assert result['title'] == '标题'
    assert calls[0][0] == 'chat'
    assert calls[0][1]['hard_timeout'] > 0


def test_copy_reviser_clears_active_downstream_channels_across_checkpoint(state, monkeypatch):
    from langgraph.checkpoint.memory import MemorySaver
    from langgraph.graph import END, START, StateGraph
    from src.nodes.v4 import copy_reviser
    from src.schemas.v4.agent_state import AgentStateV4
    copy_review.materialize_copy_preview(state)
    binding = terminal.prepare_review(state, 'v4_copy_review')['binding']
    response = terminal.build_resume_response(state, 'v4_copy_review', 'NO', '调整内容', binding)
    state.update(copy_review.apply_copy_response(state, response))
    stale_keys = ('copy_review_approval_v4', 'copy_review_route_v4', 'visible_copy_projection',
                  'content_atomization_route', 'content_atomization_issues', 'content_atom_set',
                  'content_atom_set_v4', 'atom_set', 'content_lock', 'content_lock_v4',
                  'semantic_content_model', 'semantic_content_model_v4', 'semantic_model',
                  'semantic_qa_result', 'semantic_qa', 'semantic_route', 'carousel_narrative',
                  'carousel_narrative_v4', 'narrative', 'page_brief_set', 'page_brief_set_v4',
                  'page_briefs', 'visual_direction_plan', 'authoring_qa_result', 'authoring_qa',
                  'authoring_route', 'asset_manifest', 'asset_manifest_v4', 'assets',
                  'asset_resolution_result', 'asset_resolution_result_v4', 'asset_transaction_evidence',
                  'unresolved_optional_assets', 'asset_resolver_route', 'layout_programs', 'family_tokens',
                  'carousel_design_plan', 'carousel_design_plan_v4', 'design_plan_qa_result',
                  'design_plan_qa_result_v4', 'design_metrics_qa_result', 'render_manifest',
                  'render_manifest_v4', 'render_qa_result', 'render_qa_result_v4', 'render_route',
                  'visual_critique', 'visual_critique_v4', 'critic_route',
                  'human_review_decision', 'human_review_decision_v4',
                  'human_review_decision_reference', 'human_review_decision_reference_v4',
                  'review_workspace', 'review_workspace_v4', 'review_workspace_reference',
                  'review_workspace_reference_v4', 'final_policy_attestation',
                  'final_policy_attestation_v4', 'final_policy_guard_passed_v4',
                  'human_review_route_context_v4', 'human_review_route_evidence_v4',
                  'human_review_revision_request_v4', 'revision_request_v4', 'revision_invalidation_v4',
                  'normalized_failures_v4', 'review_route', 'visual_route', 'route', 'review_status',
                  'visual_aesthetic_override', 'review_round', 'shadow_bundle_path', 'shadow_manifest_v4',
                  'manual_candidate_requested_v4', 'revision_route', 'asset_transaction_paths', 'artifact_paths',
                  'artifact_paths_v4', 'asset_resolution_result_sha256_v4',
                  'revision_asset_source_v4', 'revision_grammar_source_v4', 'revision_aesthetic_feedback_v4')
    state.update({key: 'stale' for key in stale_keys})
    state['human_review_history_v4'] = 'retained-review-history'
    state['manual_review_history_v4'] = ('retained-manual-history',)
    monkeypatch.setattr(copy_reviser, 'get_model', lambda *_: type('Model', (), {
        'execute': lambda self, messages: {'title': '新标题', 'cover_copy': '新封面',
                                          'content': '新正文', 'hashtags': ['护肤']}})())
    builder = StateGraph(AgentStateV4)
    builder.add_node('copy_reviser', copy_reviser.copy_reviser_node)
    builder.add_edge(START, 'copy_reviser')
    builder.add_edge('copy_reviser', END)
    graph = builder.compile(checkpointer=MemorySaver(), interrupt_after=['copy_reviser'])
    config = {'configurable': {'thread_id': 'copy-invalidation'}}
    graph.invoke(state, config)
    snapshot = graph.get_state(config)
    for key in stale_keys:
        assert snapshot.values.get(key) is None, key
    assert snapshot.values['human_review_history_v4'] == 'retained-review-history'
    assert tuple(snapshot.values['manual_review_history_v4']) == ('retained-manual-history',)
    resumed = graph.invoke(None, config)
    for key in stale_keys:
        assert resumed.get(key) is None, key
