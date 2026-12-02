"""A stock photo may satisfy several independently owned asset directives."""

import hashlib
from pathlib import Path

import pytest

from src.asset_resolver.resolver import _decode_raster, _safe_component, resolve_asset_directives
from src.asset_resolver.v4 import resolve_v4_asset_directives
from src.asset_resolver.v4_reuse import reuse_asset_resolution_for_revision
from src.schemas.v4.content import canonical_sha256_v4
from src.schemas.v4.direction import AssetDirectiveV4
from src.visual_runtime.artifact_identity import ArtifactIdentity, ensure_artifact_paths, resolve_artifact_paths
from tests.asset_resolver.test_directive_resolution import AlwaysSafeChecker, SearchProvider, candidate, image_bytes, make_asset_directive


def paths_at(root: Path, revision: str = 'revision-1'):
    return ensure_artifact_paths(resolve_artifact_paths(root, ArtifactIdentity('run', 'candidate-1', revision)))


def resolve(paths, directives):
    return resolve_asset_directives(
        directives=directives, run_id='run', artifact_paths=paths,
        search_provider=SearchProvider([candidate()]), safety_checker=AlwaysSafeChecker(),
    )


@pytest.mark.parametrize('same_page', [False, True])
def test_same_photo_has_unique_stable_directive_bindings(tmp_path, same_page):
    directives = (
        make_asset_directive(directive_id='asset-1', page_id='page-1'),
        make_asset_directive(directive_id='asset-2', page_id='page-1' if same_page else 'page-2'),
    )
    first = resolve(paths_at(tmp_path / 'first'), directives)
    second = resolve(paths_at(tmp_path / 'second'), tuple(reversed(directives)))
    items = first.manifest.items
    assert len(items) == 2
    assert len({item.asset_id for item in items}) == 2
    assert len({item.local_path for item in items}) == 2
    assert len({item.sha256 for item in items}) == 1
    assert {item.directive_id: item.asset_id for item in items} == {
        item.directive_id: item.asset_id for item in second.manifest.items
    }
    assert tuple(item.page_id for item in items) == tuple(d.page_id for d in directives)
    assert all(item.internal_provenance['source_url'] == candidate().source_url for item in items)
    assert first.transaction_evidence.resolved_directive_ids == ('asset-1', 'asset-2')


def test_raw_directive_identity_survives_filename_sanitization(tmp_path):
    directives = tuple(make_asset_directive(directive_id=name) for name in ('asset/a', 'asset?a'))
    assert _safe_component(directives[0].directive_id) == _safe_component(directives[1].directive_id)
    result = resolve(paths_at(tmp_path), directives)
    assert len({item.asset_id for item in result.manifest.items}) == 2
    assert len({item.local_path for item in result.manifest.items}) == 2


def test_failed_old_manifest_files_do_not_block_corrected_resolution(tmp_path):
    paths = paths_at(tmp_path)
    directives = tuple(make_asset_directive(directive_id=f'asset-{i}', page_id=f'page-{i}') for i in (1, 2))
    raw, extension, _, _ = _decode_raster(image_bytes())
    digest = hashlib.sha256(raw).hexdigest()
    old_files = []
    (paths.asset_root / 'search').mkdir()
    for directive in directives:
        path = paths.asset_root / 'search' / f'{directive.directive_id}-pexels-photo-1-{digest[:16]}{extension}'
        path.write_bytes(raw)
        old_files.append(path)
    result = resolve(paths, directives)
    assert len({item.asset_id for item in result.manifest.items}) == 2
    assert all(Path(item.local_path) not in old_files for item in result.manifest.items)
    assert all(path.read_bytes() == raw for path in old_files)


def test_same_photo_bindings_pass_real_v4_resolution_and_revision_reuse(tmp_path):
    directives = tuple(AssetDirectiveV4(
        directive_id=f'asset-{i}', page_id=f'page-{i}', role='skin_example', purpose='evidence',
        supports_fragment_refs=(f'fragment-{i}',), required=True, preferred_source='licensed_search',
        query_or_prompt='skin texture', orientation='portrait',
    ) for i in (1, 2))
    source_paths = paths_at(tmp_path)
    source = resolve_v4_asset_directives(
        directives=directives, run_id='run', transaction_id='revision-1', artifact_paths=source_paths,
        search_provider=SearchProvider([candidate(width=1080, height=1440)], raw=image_bytes(1080, 1440)),
        safety_checker=AlwaysSafeChecker(),
    )
    target_paths = paths_at(tmp_path, 'revision-2')
    reused = reuse_asset_resolution_for_revision(
        source_result=source, source_result_sha256=canonical_sha256_v4(source),
        source_paths=source_paths, source_directives=directives,
        target_paths=target_paths, target_directives=directives,
    )
    assert reused is not None
    assert tuple(item.asset_id for item in reused.manifest.items) == tuple(item.asset_id for item in source.manifest.items)
    assert len({item.asset_id for item in reused.manifest.items}) == 2
    assert all(item.transaction_id == 'revision-2' for item in reused.manifest.items)
    assert all(Path(new.local_path).read_bytes() == Path(old.local_path).read_bytes()
               for old, new in zip(source.manifest.items, reused.manifest.items, strict=True))


def test_long_provider_identity_remains_compatible_with_human_review(tmp_path):
    from src.schemas.v4.review import AssetReviewDecisionV4

    result = resolve_asset_directives(
        directives=(make_asset_directive(),), run_id='run', artifact_paths=paths_at(tmp_path),
        search_provider=SearchProvider([candidate(provider_asset_id='x' * 90)]),
        safety_checker=AlwaysSafeChecker(),
    )
    item = result.manifest.items[0]
    decision = AssetReviewDecisionV4.create(
        asset_id=item.asset_id, asset_sha256=item.sha256, decision='approved',
    )
    assert len(decision.asset_id) <= 160
    assert item.internal_provenance['source_url'] == candidate().source_url


def test_long_directives_have_bounded_noncolliding_filenames(tmp_path):
    directives = tuple(make_asset_directive(directive_id='asset-' + 'x' * 170 + suffix) for suffix in ('a', 'b'))
    result = resolve(paths_at(tmp_path), directives)
    assert len({item.asset_id for item in result.manifest.items}) == 2
    assert len({item.local_path for item in result.manifest.items}) == 2
    assert all(len(Path(item.local_path).name.encode()) <= 255 for item in result.manifest.items)


def test_legacy_approved_long_search_filename_is_still_reusable(tmp_path):
    from src.schemas.assets import AssetManifest

    directive = AssetDirectiveV4(
        directive_id='asset-' + 'x' * 170, page_id='page-1', role='skin_example', purpose='evidence',
        supports_fragment_refs=('fragment-1',), required=True, preferred_source='licensed_search',
        query_or_prompt='skin texture', orientation='portrait',
    )
    source_paths = paths_at(tmp_path)
    source = resolve_v4_asset_directives(
        directives=(directive,), run_id='run', transaction_id='revision-1', artifact_paths=source_paths,
        search_provider=SearchProvider([candidate(width=1080, height=1440)], raw=image_bytes(1080, 1440)),
        safety_checker=AlwaysSafeChecker(),
    )
    item = source.manifest.items[0]
    old_id = 'pexels-photo-1'
    old_path = source_paths.asset_root/'search'/f'{directive.directive_id}-{old_id}-{item.sha256[:16]}{Path(item.local_path).suffix}'
    Path(item.local_path).rename(old_path)
    old_item = item.model_copy(update={'asset_id': old_id, 'local_path': str(old_path)})
    source = source.model_copy(update={'manifest': AssetManifest(items=(old_item,))})
    target_paths = paths_at(tmp_path, 'revision-2')
    result = reuse_asset_resolution_for_revision(
        source_result=source, source_result_sha256=canonical_sha256_v4(source),
        source_paths=source_paths, source_directives=(directive,),
        target_paths=target_paths, target_directives=(directive,),
    )
    assert result is not None
    assert result.manifest.items[0].asset_id == old_id
    assert Path(result.manifest.items[0].local_path).read_bytes() == old_path.read_bytes()
