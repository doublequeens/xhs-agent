import pytest
from tests.asset_resolver.test_v4_reuse import world

from src.nodes.v4.revision import revision_node
from src.schemas.v4.revision import FailureFingerprintV4, NormalizedFailureV4, VisualExecutionInterrupted


def failure(code='PAGE_CONTENT_OVERSIZED', node='V4_AUTHORING_QA'):
    return NormalizedFailureV4.from_fingerprint(FailureFingerprintV4.create(
        node=node, page_id='page-1', failure_code=code,
        affected_fragment_ids=('fragment-1',), geometry_region='body'))


def test_working_identity_and_durable_budget():
    state = {'candidate_id': 'c', 'revision_id': 'revision-1', 'revision': 1,
             'revision_history_v4': (), 'normalized_failures_v4': (failure(),)}
    first = revision_node(state)
    assert (first['revision'], first['revision_id'], first['parent_revision_id']) == (2, 'revision-2', 'revision-1')
    assert first['revision_history_v4'][-1].prior_revision_id is None
    state.update(first)
    state['normalized_failures_v4'] = (failure(),)
    second = revision_node(state)
    assert (second['revision'], second['revision_id'], second['parent_revision_id']) == (3, 'revision-3', 'revision-2')
    assert second['revision_history_v4'][-1].prior_revision_id == 'revision-2'
    state.update(second)
    state['normalized_failures_v4'] = (failure(),)
    with pytest.raises(VisualExecutionInterrupted):
        revision_node(state)


def test_reflow_routes_to_authoring_and_invalidates_old_evidence():
    state = {'candidate_id': 'c', 'revision_id': 'revision-1', 'revision': 1,
             'revision_history_v4': (), 'normalized_failures_v4': (failure('RENDER_OVERFLOW', 'V4_RENDER_QA'),),
             'layout_programs': ('old',), 'compiled_pages': ('old',), 'asset_resolution_result': 'old'}
    patch = revision_node(state)
    assert patch['revision_route'] == 'authoring_reviser'
    assert patch['revision_request_v4'].permitted_operations == ('REFLOW',)
    assert patch['layout_programs'] is None
    assert patch['compiled_pages'] is None
    assert patch['asset_resolution_result'] is None


def test_asset_source_is_captured_with_independent_digest(world):
    result, paths, directives, _ = world
    from tests.nodes.v4.test_layout import _upstream
    from src.schemas.v4.content import canonical_sha256_v4
    state = {'candidate_id': 'candidate', 'revision_id': 'revision-1', 'revision': 1,
             'revision_history_v4': (), 'normalized_failures_v4': (failure(),),
             'asset_resolution_result': result, 'artifact_paths': paths,
             'visual_direction_plan': _upstream()[3],
             'asset_resolution_result_sha256_v4': canonical_sha256_v4(result.model_dump(mode='json'))}
    patch = revision_node(state)
    assert patch['revision_asset_source_v4']['source_result_sha256'] == state['asset_resolution_result_sha256_v4']
    assert patch['asset_resolution_result'] is None


def test_asset_node_rebinds_verified_result_under_new_revision(tmp_path):
    from pathlib import Path
    from tests.nodes.v4.test_assets import _authored_state, GenerationProvider, SafeChecker
    from src.nodes.v4.assets import asset_resolver_node
    state = _authored_state()
    from tests.asset_resolver.test_v4_reuse import OfflineGenerator
    class CountingGenerator(OfflineGenerator):
        calls = 0
        def generate(self, *args, **kwargs):
            self.calls += 1
            return super().generate(*args, **kwargs)
    provider = CountingGenerator()
    initial = asset_resolver_node(state, generation_provider=provider, safety_checker=SafeChecker(), base_root=tmp_path)
    state.update(initial)
    state['revision_history_v4'] = ()
    state['normalized_failures_v4'] = (failure(),)
    patch = revision_node(state)
    source = patch['revision_asset_source_v4']
    rebound = asset_resolver_node({**state, 'revision': 2, 'revision_id': 'revision-2',
                                    'parent_revision_id': 'revision-1', 'revision_asset_source_v4': source},
                                   generation_provider=provider, safety_checker=SafeChecker(), base_root=tmp_path)
    old = Path(initial['asset_manifest'].items[0].local_path)
    new = Path(rebound['asset_manifest'].items[0].local_path)
    assert new != old and new.read_bytes() == old.read_bytes()
    assert provider.calls == 1
    assert rebound['revision_asset_source_v4'] is None


def test_actual_graph_checkpoint_routes_reflow_to_authoring():
    from langgraph.checkpoint.memory import InMemorySaver
    from src.graph_v4 import create_graph_v4
    class Ledger:
        def record_revision_event(self, run_id, event): pass
    graph = create_graph_v4(checkpointer=InMemorySaver(), gateway=Ledger())
    config = {'configurable': {'thread_id': 'revision-route-test'}}
    state = {'run_id': 'run-1', 'candidate_id': 'c', 'revision_id': 'revision-1', 'revision': 1,
             'revision_history_v4': (), 'normalized_failures_v4': (failure('RENDER_OVERFLOW', 'V4_RENDER_QA'),),
             'route': 'revision', 'visual_route': 'revision'}
    graph.update_state(config, state, as_node='composition_planning')
    graph.invoke(None, config, interrupt_before=['visual_authoring'])
    checkpoint = graph.get_state(config)
    assert checkpoint.next == ('visual_authoring',)
    assert checkpoint.values['revision_id'] == 'revision-2'
    assert checkpoint.values['revision_history_v4'][-1].revision_id == 'revision-2'


def test_actual_checkpoint_preserves_asset_carry(tmp_path):
    from langgraph.checkpoint.memory import InMemorySaver
    from src.graph_v4 import create_graph_v4
    from src.nodes.v4.assets import asset_resolver_node
    from tests.nodes.v4.test_assets import _authored_state, SafeChecker
    from tests.asset_resolver.test_v4_reuse import OfflineGenerator
    class Ledger:
        def record_revision_event(self, run_id, event): pass
    state = _authored_state()
    state.update(asset_resolver_node(state, generation_provider=OfflineGenerator(), safety_checker=SafeChecker(), base_root=tmp_path))
    state.update(revision_history_v4=(), normalized_failures_v4=(failure(),), route='revision', visual_route='revision')
    graph = create_graph_v4(checkpointer=InMemorySaver(), gateway=Ledger())
    config = {'configurable': {'thread_id': 'asset-carry-test'}}
    graph.update_state(config, state, as_node='composition_planning')
    graph.invoke(None, config, interrupt_before=['visual_authoring'])
    checkpoint = graph.get_state(config).values
    assert checkpoint['revision_asset_source_v4']['source_result_sha256'] == state['asset_resolution_result_sha256_v4']
    rebound = asset_resolver_node({**state, **checkpoint, 'authoring_qa_result': state['authoring_qa_result'],
        'page_brief_set': state['page_brief_set'], 'narrative': state['narrative'], 'visual_direction_plan': state['visual_direction_plan']}, base_root=tmp_path)
    assert rebound['asset_manifest'].items[0].transaction_id == 'revision-2'


def test_critic_revision_delivers_observations_to_authoring(tmp_path):
    from tests.nodes.v4.test_design_qa import _fixture
    from tests.visual_design.v4.test_v4_render_qa import _world
    from tests.visual_ai.test_gateway import QueueWorker, make_gateway, success
    from src.nodes.v4.critic import aesthetic_critic_node
    from src.nodes.v4.design_qa import aggregate_design_qa
    from src.nodes.v4.revision import revision_node
    from src.visual_design.v4.render_qa import evaluate_v4_render
    from src.schemas.v4.critique import AestheticPagePassV4,AestheticPageDraftV4,AestheticSetPassV4,AestheticSetDraftV4,AestheticIssueDraftV4
    values=_world(tmp_path/'world'); fixture=_fixture(); q3=evaluate_v4_render(**values)
    q2=aggregate_design_qa(semantic_qa=fixture['q0'],authoring_qa=fixture['q1'],carousel_design_plan=values['design_plan'],content_atom_set=values['content_atom_set'],content_lock=values['content_lock'],semantic_content_model=values['semantic_content_model'],page_brief_set=values['page_brief_set'],visual_direction_plan=values['visual_direction_plan'],asset_manifest=values['asset_manifest'])
    ids=values['render_manifest'].page_ids
    first=AestheticPagePassV4(pages=tuple(AestheticPageDraftV4(page_id=id,hierarchy=90,readability=90,composition=90,whitespace=90,visual_focus=90,asset_integration=90) for id in ids))
    second=AestheticSetPassV4(set_evaluation=AestheticSetDraftV4(rhythm=60,repetition=90,family_consistency=90,cover_body_consistency=90,issues=(AestheticIssueDraftV4(severity='major',dimension='rhythm',page_ids=(ids[0],),evidence='all pages repeat the same centered text stack without pacing'),)))
    worker=QueueWorker(success(first.model_dump_json()),success(second.model_dump_json())); gateway,_=make_gateway(tmp_path/'gateway',worker=worker)
    state={**values,'carousel_design_plan':values['design_plan'],'run_id':q3.artifact_identity.run_id,'run_mode':'shadow','candidate_id':q3.artifact_identity.candidate_id,'revision_id':q3.artifact_identity.revision_id,'semantic_qa_result':fixture['q0'],'authoring_qa_result':fixture['q1'],'design_plan_qa_result_v4':q2,'render_qa_result_v4':q3,'revision_history_v4':()}
    initial=aesthetic_critic_node(state,gateway=gateway)
    patch=revision_node({**state,**initial})
    assert patch['revision_route'] == 'authoring_reviser'
    from src.nodes.v4.authoring import _authoring_revision_feedback
    feedback = _authoring_revision_feedback({**state, **patch})
    assert feedback['aesthetic']['issues'][0]['evidence'] == 'all pages repeat the same centered text stack without pacing'
    assert feedback['aesthetic']['set_evaluation']['rhythm'] == 60
    assert len(feedback['aesthetic']['pages']) == len(ids)
    assert patch['visual_critique'] is None
    assert patch['revision_id'] == 'revision-2'



def test_authorized_grammar_is_consumed_by_composition():
    from tests.visual_design.v4.test_revisions import _approved_layout_context
    from tests.nodes.v4.test_layout import _direction_upstream
    from src.nodes.v4.composition import composition_planning_node
    from src.schemas.v4.direction import VisualDirectionPlanV4
    from src.schemas.v4.content import canonical_sha256_v4
    from src.schemas.assets import AssetManifest
    pages, old_plan = _approved_layout_context("image_annotation")
    _, _, _, _, direction, _ = _direction_upstream()
    data = direction.model_dump(mode='python', exclude={'canonical_sha256'})
    data.update(page_brief_set=pages, page_brief_set_sha256=pages.canonical_sha256)
    direction = VisualDirectionPlanV4(**data, canonical_sha256=canonical_sha256_v4(data))
    issue = failure('IMAGE_TEXT_AREA_RATIO', 'V4_DESIGN_QA')
    state = {'candidate_id': 'candidate-a', 'revision_id': 'revision-1', 'revision': 1,
             'revision_history_v4': (), 'normalized_failures_v4': (issue,),
             'page_brief_set': pages, 'carousel_design_plan': old_plan}
    patch = revision_node(state)
    result = composition_planning_node({**state, **patch, 'page_brief_set': pages,
                'visual_direction_plan': direction, 'asset_manifest': AssetManifest(items=())})
    assert result['layout_programs'][0].grammar_id == 'image_annotation'
    assert result['revision_request_v4'] is None


def test_reflow_feedback_reaches_authoring_without_changing_lock():
    from tests.nodes.v4.test_authoring import _state, _draft, RecordingGateway
    from src.nodes.v4.authoring import visual_authoring_node
    initial = _state()
    working = {'candidate_id': initial['candidate_id'], 'revision_id': initial['revision_id'],
        'revision': 1, 'revision_history_v4': (),
        'normalized_failures_v4': (failure('RENDER_OVERFLOW', 'V4_RENDER_QA'),)}
    patch = revision_node(working)
    gateway = RecordingGateway(_draft(), [])
    produced = visual_authoring_node({**initial, **patch}, gateway=gateway)
    request = gateway.calls[0][0]
    failed = request.payload['revision_feedback']['failed_checks'][0]['failures'][0]
    assert failed['affected_fragment_ids'] == ('fragment-1',)
    assert failed['geometry_region'] == 'body'
    assert request.revision_id == 'revision-2'
    assert produced['content_lock'].canonical_sha256 == initial['content_lock'].canonical_sha256


def test_changed_directives_resolve_fresh(tmp_path):
    from tests.nodes.v4.test_assets import _authored_state, SafeChecker
    from tests.asset_resolver.test_v4_reuse import OfflineGenerator
    from tests.nodes.v4.test_authoring import _draft, _state, RecordingGateway
    from src.nodes.v4.authoring import visual_authoring_node
    from src.nodes.v4.assets import asset_resolver_node
    from src.schemas.v4.direction import AssetDirectiveDraftV4, VisualAuthoringDraftV4
    class CountingGenerator(OfflineGenerator):
        calls = 0
        def generate(self, *args, **kwargs):
            self.calls += 1
            return super().generate(*args, **kwargs)
    provider = CountingGenerator()
    original = _authored_state()
    resolved = asset_resolver_node(original, generation_provider=provider, safety_checker=SafeChecker(), base_root=tmp_path)
    old = {**original, **resolved, 'revision_history_v4': (), 'normalized_failures_v4': (failure(),)}
    patch = revision_node(old)
    draft = _draft()
    directive = AssetDirectiveDraftV4(directive_id='asset-1', page_id='page-1', role='skin_example', purpose='decorative',
        supports_fragment_refs=('fragment-0',), required=True, preferred_source='generate', fallback_source='none',
        query_or_prompt='text-free skin texture', negative_constraints=('watermark',), orientation='portrait')
    first = draft.page_brief_set.pages[0].model_copy(update={'asset_directives': (directive,)})
    updated = draft.page_brief_set.model_copy(update={'pages': (first, *draft.page_brief_set.pages[1:])})
    authored = visual_authoring_node({**_state(), **patch}, gateway=RecordingGateway(VisualAuthoringDraftV4(narrative=draft.narrative, page_brief_set=updated), []))
    assert authored['authoring_qa_result'].passed
    result = asset_resolver_node({**old, **patch, **authored}, generation_provider=provider, safety_checker=SafeChecker(), base_root=tmp_path)
    assert provider.calls == 2
    assert result['asset_manifest'].items[0].transaction_id == 'revision-2'


def test_human_asset_rejection_bridge_requires_verified_context(tmp_path):
    from tests.review.test_v4_decisions import _inputs, _submit
    from src.review.v4_workspace import build_review_workspace
    from src.schemas.v4.review import HumanReviewIntentV4
    inputs = _inputs(tmp_path, with_asset=True)
    workspace = build_review_workspace(inputs)
    result = _submit(workspace, inputs, HumanReviewIntentV4(action='REJECT_OR_REPLACE_ASSET',
        asset_ids=('fixture-asset',), rationale='Replace this unsuitable asset.'))
    state = {**result.state_patch, 'run_id': inputs.artifact_paths.identity.run_id,
             'candidate_id': inputs.artifact_paths.identity.candidate_id,
             'revision_id': inputs.artifact_paths.identity.revision_id, 'revision': 1,
             'revision_history_v4': ()}
    patch = revision_node(state)
    assert patch['revision_id'] == 'revision-2'
    assert patch['revision_request_v4'].target_layer == 'ASSET'
    assert patch['revision_route'] == 'asset_resolver'
    with pytest.raises(ValueError):
        revision_node({**state, 'human_review_route_context_v4': None})
    forged = failure('HUMAN_REVIEW_ASSET_REJECTED', 'V4_HUMAN_REVIEW')
    with pytest.raises(ValueError, match='verified matching rejection'):
        revision_node({**state, 'normalized_failures_v4': (forged,)})


def test_human_exhaustion_fails_explicitly_but_automatic_q4_returns_to_review():
    from src.graph_v4 import _revision_node_with_aesthetic_exhaustion
    def exhausted(state):
        raise VisualExecutionInterrupted(failure_node='V4_VISUAL_CRITIC', candidate_id='c',
            revision_id='revision-3', repeated_fingerprints=('a' * 64,), consumed_budget=3,
            recovery_action='START_NEW_CANDIDATE')
    wrapped = _revision_node_with_aesthetic_exhaustion(exhausted, gateway=None)
    critique = object()
    with pytest.raises(VisualExecutionInterrupted):
        wrapped({'visual_critique': critique, 'review_status': 'revision_requested', 'human_review_route_context_v4': object()})
    assert wrapped({'visual_critique': critique})['revision_route'] == 'review_workspace_builder'


def test_real_graph_bridges_verified_human_asset_route(tmp_path):
    from langgraph.checkpoint.memory import InMemorySaver
    from src.graph_v4 import create_graph_v4
    from tests.review.test_v4_decisions import _inputs, _submit
    from src.review.v4_workspace import build_review_workspace
    from src.schemas.v4.review import HumanReviewIntentV4
    inputs = _inputs(tmp_path, with_asset=True)
    result = _submit(build_review_workspace(inputs), inputs, HumanReviewIntentV4(
        action='REJECT_OR_REPLACE_ASSET', asset_ids=('fixture-asset',), rationale='Replace unsuitable asset.'))
    class Ledger:
        def record_revision_event(self, run_id, event): pass
    identity = inputs.artifact_paths.identity
    state = {**result.state_patch, 'run_id': identity.run_id, 'candidate_id': identity.candidate_id,
        'revision_id': identity.revision_id, 'revision': 1, 'revision_history_v4': (),
        'asset_manifest': inputs.asset_manifest, 'artifact_paths': inputs.artifact_paths,
        'visual_direction_plan': inputs.visual_direction_plan}
    graph = create_graph_v4(checkpointer=InMemorySaver(), gateway=Ledger())
    config = {'configurable': {'thread_id': 'human-asset-revision'}}
    graph.update_state(config, state, as_node='human_review')
    graph.invoke(None, config, interrupt_before=['asset_resolver'])
    saved = graph.get_state(config)
    assert saved.next == ('asset_resolver',)
    assert saved.values['revision_id'] == 'revision-2'
    assert saved.values['revision_request_v4'].target_layer == 'ASSET'
    assert saved.values['asset_manifest'] is None


def test_invalid_saved_direction_does_not_append_ledger(world):
    result, paths, _, _ = world
    from src.schemas.v4.content import canonical_sha256_v4
    class Ledger:
        events = []
        def record_revision_event(self, run_id, event): self.events.append(event)
    ledger = Ledger()
    state = {'run_id': 'run', 'candidate_id': 'candidate', 'revision_id': 'revision-1', 'revision': 1,
        'revision_history_v4': (), 'normalized_failures_v4': (failure(),),
        'asset_resolution_result': result, 'asset_resolution_result_sha256_v4': canonical_sha256_v4(result.model_dump(mode='json')),
        'artifact_paths': paths, 'visual_direction_plan': {'invalid': 'direction'}}
    with pytest.raises(ValueError): revision_node(state, gateway=ledger)
    assert ledger.events == []


def test_invalid_critique_does_not_append_ledger(tmp_path):
    from tests.nodes.v4.test_design_qa import _fixture
    from tests.visual_design.v4.test_v4_render_qa import _world
    from src.nodes.v4.design_qa import aggregate_design_qa
    from src.visual_design.v4.render_qa import evaluate_v4_render
    class Ledger:
        events = []
        def record_revision_event(self, run_id, event): self.events.append(event)
    values = _world(tmp_path); fixture = _fixture(); q3 = evaluate_v4_render(**values)
    q2 = aggregate_design_qa(semantic_qa=fixture['q0'],authoring_qa=fixture['q1'],carousel_design_plan=values['design_plan'],content_atom_set=values['content_atom_set'],content_lock=values['content_lock'],semantic_content_model=values['semantic_content_model'],page_brief_set=values['page_brief_set'],visual_direction_plan=values['visual_direction_plan'],asset_manifest=values['asset_manifest'])
    ledger = Ledger(); identity = q3.artifact_identity
    state = {**values, 'run_id': identity.run_id, 'candidate_id': identity.candidate_id,
        'revision_id': identity.revision_id, 'revision': 1, 'revision_history_v4': (),
        'normalized_failures_v4': (failure('AESTHETIC_REVIEW_FAILED', 'V4_VISUAL_CRITIC'),),
        'semantic_qa_result': fixture['q0'], 'authoring_qa_result': fixture['q1'],
        'design_plan_qa_result_v4': q2, 'render_qa_result_v4': q3, 'visual_critique': {'invalid': True}}
    with pytest.raises(ValueError): revision_node(state, gateway=ledger)
    assert ledger.events == []


@pytest.mark.parametrize('required', [True, False])
def test_generated_under_minimum_is_rejected_by_resolver(tmp_path, required, monkeypatch):
    from tests.nodes.v4.test_assets import _authored_state, GenerationProvider, SafeChecker
    from src.nodes.v4.assets import asset_resolver_node
    from src.visual_design.model_retry import VisualProductionInterrupted
    from io import BytesIO
    from PIL import Image
    import tests.nodes.v4.test_assets as fixtures
    image = BytesIO(); Image.new("RGB", (300, 400)).save(image, format="PNG")
    monkeypatch.setattr(fixtures, "_image_bytes", lambda: image.getvalue())
    state = _authored_state(required=required)
    if required:
        with pytest.raises(VisualProductionInterrupted) as error:
            asset_resolver_node(state, generation_provider=GenerationProvider(), safety_checker=SafeChecker(), base_root=tmp_path)
        assert 'dimensions' in str(error.value.errors).lower()
        from src.visual_runtime.artifact_identity import ArtifactIdentity, resolve_artifact_paths
        paths = resolve_artifact_paths(tmp_path, ArtifactIdentity(state['run_id'], state['candidate_id'], state['revision_id']))
        assert (paths.asset_root / 'recovery.json').is_file()
    else:
        result = asset_resolver_node(state, generation_provider=GenerationProvider(), safety_checker=SafeChecker(), base_root=tmp_path)
        assert not result['asset_manifest'].items
        assert len(result['unresolved_optional_assets']) == 1


def test_sqlite_checkpoint_crash_replay_and_two_round_budget(tmp_path):
    import sqlite3
    from langgraph.checkpoint.sqlite import SqliteSaver
    from src.visual_runtime.checkpointing import checkpoint_serializer
    from src.visual_runtime.attempt_ledger import AttemptLedger
    from src.graph_v4 import create_graph_v4
    from tests.nodes.v4.test_assets import _authored_state, SafeChecker
    from tests.asset_resolver.test_v4_reuse import OfflineGenerator
    from src.nodes.v4.assets import asset_resolver_node
    state = _authored_state()
    state.update(asset_resolver_node(state, generation_provider=OfflineGenerator(), safety_checker=SafeChecker(), base_root=tmp_path / 'artifacts'))
    state.update(revision_history_v4=(), normalized_failures_v4=(failure(),), route='revision', visual_route='revision')
    config = {'configurable': {'thread_id': 'sqlite-replay'}}
    ledger = AttemptLedger(tmp_path / 'ledger.sqlite')
    database = tmp_path / 'checkpoint.sqlite'
    try:
        with sqlite3.connect(database, check_same_thread=False) as connection:
            graph = create_graph_v4(checkpointer=SqliteSaver(connection, serde=checkpoint_serializer()), gateway=ledger)
            graph.update_state(config, state, as_node='composition_planning')
            # Simulate a process dying after the ledger commit and before the
            # graph applies its state patch.
            first = revision_node(state, gateway=ledger)
            assert first['revision_id'] == 'revision-2'
        with sqlite3.connect(database, check_same_thread=False) as connection:
            graph = create_graph_v4(checkpointer=SqliteSaver(connection, serde=checkpoint_serializer()), gateway=ledger)
            graph.invoke(None, config, interrupt_before=['visual_authoring'])
            restored = graph.get_state(config).values
            assert restored['revision_asset_source_v4']['source_result_sha256'] == state['asset_resolution_result_sha256_v4']
            rebound = asset_resolver_node({**state, **restored, 'authoring_qa_result': state['authoring_qa_result'],
                'narrative': state['narrative'], 'page_brief_set': state['page_brief_set'],
                'visual_direction_plan': state['visual_direction_plan']}, base_root=tmp_path / 'artifacts')
            assert rebound['asset_manifest'].items[0].transaction_id == 'revision-2'
            assert len(ledger.revision_events(state['run_id'], state['candidate_id'])) == 1
            assert restored['revision_history_v4'][-1].revision_id == 'revision-2'
            graph.update_state(config, {'normalized_failures_v4': (failure(),), 'semantic_qa_result': None,
                'authoring_qa_result': None, 'route': 'revision', 'visual_route': 'revision'}, as_node='composition_planning')
            graph.invoke(None, config, interrupt_before=['visual_authoring'])
            saved = graph.get_state(config).values
            assert saved['revision_id'] == 'revision-3'
            assert len(ledger.revision_events(state['run_id'], state['candidate_id'])) == 2
            saved = {**saved, 'normalized_failures_v4': (failure(),)}
            with pytest.raises(VisualExecutionInterrupted): revision_node(saved, gateway=ledger)
            assert len(ledger.revision_events(state['run_id'], state['candidate_id'])) == 2
    finally:
        ledger.close()


def test_generated_wrong_orientation_is_rejected(tmp_path, monkeypatch):
    from io import BytesIO
    from PIL import Image
    import tests.nodes.v4.test_assets as fixtures
    from src.nodes.v4.assets import asset_resolver_node
    from src.visual_design.model_retry import VisualProductionInterrupted
    image = BytesIO(); Image.new('RGB', (2000, 1600)).save(image, format='PNG')
    monkeypatch.setattr(fixtures, '_image_bytes', lambda: image.getvalue())
    with pytest.raises(VisualProductionInterrupted) as exc:
        asset_resolver_node(fixtures._authored_state(), generation_provider=fixtures.GenerationProvider(), safety_checker=fixtures.SafeChecker(), base_root=tmp_path)
    assert 'orientation' in str(exc.value.errors).lower()


def test_legacy_invalid_source_fails_closed_preserving_evidence(tmp_path):
    from pathlib import Path
    from tests.nodes.v4.test_assets import _authored_state, GenerationProvider, SafeChecker
    from src.nodes.v4.assets import asset_resolver_node
    state = _authored_state()
    old = asset_resolver_node(state, generation_provider=GenerationProvider(), safety_checker=SafeChecker(), base_root=tmp_path)
    item = old['asset_manifest'].items[0]; old_path = Path(item.local_path); old_bytes = old_path.read_bytes()
    directive = state['visual_direction_plan'].asset_directives[0]
    invalid_old_directive = directive.model_copy(update={'min_width': 2000, 'resolution': (2000, 1440)})
    source = {'source_result': old['asset_resolution_result'], 'source_result_sha256': old['asset_resolution_result_sha256_v4'],
              'source_paths': old['artifact_paths'], 'source_directives': (invalid_old_directive,)}
    with pytest.raises(ValueError, match='dimensions'):
        asset_resolver_node({**state, 'revision_id': 'revision-2', 'revision_asset_source_v4': source}, base_root=tmp_path)
    assert old_path.read_bytes() == old_bytes
    assert source['source_result'].transaction_evidence.status == 'complete'
    assert source['source_result_sha256'] == old['asset_resolution_result_sha256_v4']


def test_real_graph_repairs_and_rebinds_compliant_generated_asset(tmp_path, monkeypatch):
    from pathlib import Path
    from langgraph.checkpoint.memory import InMemorySaver
    import src.graph_v4 as graph_module
    from src.nodes.v4.assets import asset_resolver_node
    from src.schemas.v4.direction import AssetDirectiveDraftV4, VisualAuthoringDraftV4
    from tests.nodes.v4.test_assets import _authored_state, GenerationProvider, SafeChecker
    from tests.nodes.v4.test_authoring import _draft
    state = _authored_state()
    provider = GenerationProvider()
    first = asset_resolver_node(state, generation_provider=provider, safety_checker=SafeChecker(), base_root=tmp_path)
    state.update(first)
    state.update(revision_history_v4=(), normalized_failures_v4=(failure(),), route='revision', visual_route='revision')
    draft = _draft()
    directive = AssetDirectiveDraftV4(directive_id='asset-1', page_id='page-1', role='skin_example', purpose='evidence',
        supports_fragment_refs=('fragment-0',), required=True, preferred_source='generate', fallback_source='none',
        query_or_prompt='text-free skin texture', negative_constraints=('watermark',), orientation='portrait')
    first_page = draft.page_brief_set.pages[0].model_copy(update={'asset_directives': (directive,)})
    pages = draft.page_brief_set.model_copy(update={'pages': (first_page, *draft.page_brief_set.pages[1:])})
    class Gateway:
        def record_revision_event(self, run_id, event): pass
        def invoke_structured(self, request, response_model, *args):
            return VisualAuthoringDraftV4(narrative=draft.narrative, page_brief_set=pages)
    monkeypatch.setattr(graph_module, '_asset_resolver_node_with_providers', lambda node: lambda s: node(
        s, generation_provider=provider, safety_checker=SafeChecker(), base_root=tmp_path))
    graph = graph_module.create_graph_v4(checkpointer=InMemorySaver(), gateway=Gateway())
    config = {'configurable': {'thread_id': 'generated-repair'}}
    graph.update_state(config, state, as_node='composition_planning')
    graph.invoke(None, config, interrupt_before=['composition_planning'])
    saved = graph.get_state(config)
    assert saved.next == ('composition_planning',)
    old = Path(first['asset_manifest'].items[0].local_path)
    new = Path(saved.values['asset_manifest'].items[0].local_path)
    assert old != new and old.read_bytes() == new.read_bytes()
    assert saved.values['revision_id'] == 'revision-2'
    assert provider.calls == 1
