from io import BytesIO
from pathlib import Path
import hashlib
import os

import pytest
from PIL import Image

from src.asset_resolver.v4 import resolve_v4_asset_directives
from src.schemas.v4.content import canonical_sha256_v4
from src.schemas.v4.direction import AssetDirectiveV4
from src.visual_ai.protocols import GeneratedImage
from src.visual_runtime.artifact_identity import ArtifactIdentity, ensure_artifact_paths, resolve_artifact_paths


class OfflineGenerator:
    def generate(self, request, transaction_dir):
        out = BytesIO()
        Image.new('RGB', (1080, 1440), (123, 65, 43)).save(out, format='PNG')
        raw = out.getvalue()
        path = transaction_dir / 'image.png'
        path.write_bytes(raw)
        digest = hashlib.sha256(raw).hexdigest()
        return GeneratedImage(path=path, mime_type='image/png', sha256=digest,
            provider='gemini', model='offline', prompt_sha256=request.prompt_sha256,
            response_sha256=digest, generated_at='2026-08-20T00:00:00+00:00')


@pytest.fixture
def world(tmp_path):
    directive = AssetDirectiveV4(directive_id='asset-1', page_id='page-1', role='texture',
        purpose='texture', supports_fragment_refs=('fragment-1',), required=True,
        preferred_source='generate', fallback_source='none', query_or_prompt='texture')
    source = ensure_artifact_paths(resolve_artifact_paths(tmp_path, ArtifactIdentity('run', 'candidate', 'revision-1')))
    target = ensure_artifact_paths(resolve_artifact_paths(tmp_path, ArtifactIdentity('run', 'candidate', 'revision-2')))
    result = resolve_v4_asset_directives(directives=(directive,), run_id='run', transaction_id='revision-1',
        artifact_paths=source, generation_provider=OfflineGenerator())
    return result, source, (directive,), target


def reuse(world, **kwargs):
    from src.asset_resolver.v4_reuse import reuse_asset_resolution_for_revision
    result, source, directives, target = world
    params = dict(source_result=result, source_result_sha256=canonical_sha256_v4(result), source_paths=source, source_directives=directives,
                  target_paths=target, target_directives=directives)
    params.update(kwargs)
    return reuse_asset_resolution_for_revision(**params)


def test_copy_and_retry_are_verified(world):
    result, source, _, target = world
    old = Path(result.manifest.items[0].local_path)
    raw = old.read_bytes()
    copied = reuse(world)
    item = copied.manifest.items[0]
    assert Path(item.local_path).is_relative_to(target.asset_root)
    assert Path(item.local_path).read_bytes() == raw
    assert os.stat(item.local_path).st_ino != old.stat().st_ino
    assert item.transaction_id == 'revision-2'
    assert copied.transaction_evidence.transaction_root == str(target.asset_root)
    assert reuse(world) == copied
    assert old.read_bytes() == raw
    Path(item.local_path).write_bytes(b'tampered')
    with pytest.raises(ValueError): reuse(world)


def test_changed_directive_is_fresh_resolution(world):
    directive = world[2][0].model_copy(update={'purpose': 'decorative'})
    assert reuse(world, target_directives=(directive,)) is None


def test_corrupt_source_evidence_and_bytes_rejected(world):
    result = world[0]
    bad_evidence = result.transaction_evidence.model_copy(update={'resolved_directive_ids': ()})
    with pytest.raises(ValueError): reuse(world, source_result=result.model_copy(update={'transaction_evidence': bad_evidence}))
    item = result.manifest.items[0]
    bad_item = item.model_copy(update={'internal_provenance': {'provider': 'bogus'}})
    with pytest.raises(ValueError): reuse(world, source_result=result.model_copy(update={'manifest': result.manifest.model_copy(update={'items': (bad_item,)})}))
    Path(item.local_path).write_bytes(b'changed')
    with pytest.raises(ValueError): reuse(world)


def test_required_unresolved_and_foreign_identity_rejected(world):
    result = world[0]
    evidence = result.transaction_evidence.model_copy(update={'resolved_directive_ids': (), 'unresolved_optional_directive_ids': ('asset-1',)})
    from src.schemas.assets import AssetManifest, UnresolvedOptionalAsset
    result = result.model_copy(update={'manifest': AssetManifest(items=()), 'unresolved_optional_assets': (UnresolvedOptionalAsset(directive_id='asset-1', page_id='page-1', reason='failure'),), 'transaction_evidence': evidence})
    with pytest.raises(ValueError): reuse(world, source_result=result)
    target = ensure_artifact_paths(resolve_artifact_paths(world[1].base_root, ArtifactIdentity('run', 'other', 'revision-2')))
    with pytest.raises(ValueError): reuse(world, target_paths=target)


@pytest.mark.parametrize('kind', ['symlink', 'hardlink'])
def test_unsafe_source_links_rejected(world, kind):
    path = Path(world[0].manifest.items[0].local_path)
    other = path.parent / 'other.png'
    if kind == 'hardlink':
        os.link(path, other)
    else:
        path.rename(other)
        path.symlink_to(other)
    with pytest.raises(ValueError): reuse(world)


@pytest.mark.parametrize('kind', ['symlink', 'hardlink'])
def test_unsafe_target_links_rejected(world, kind):
    copied = reuse(world)
    path = Path(copied.manifest.items[0].local_path)
    other = path.parent / 'other.png'
    if kind == 'hardlink':
        os.link(path, other)
    else:
        path.rename(other)
        path.symlink_to(other)
    with pytest.raises(ValueError): reuse(world)


def test_conflicting_marker_and_unbound_file_rejected(world):
    result, source, _, target = world
    relative = Path(result.manifest.items[0].local_path).relative_to(source.asset_root)
    path = target.asset_root / relative
    path.parent.mkdir(parents=True)
    path.write_bytes(Path(result.manifest.items[0].local_path).read_bytes())
    with pytest.raises(ValueError): reuse(world)
    path.unlink()
    reuse(world)
    (target.asset_root / '.v4-reuse.json').write_text('{}')
    with pytest.raises(ValueError): reuse(world)


def test_unchanged_optional_unresolved_is_preserved(world):
    _, source, directives, target = world
    optional = directives[0].model_copy(update={'required': False, 'directive_id': 'optional'})
    result = resolve_v4_asset_directives(directives=(optional,), run_id='run', transaction_id='revision-1', artifact_paths=source)
    copied = reuse(world, source_result=result, source_result_sha256=canonical_sha256_v4(result), source_directives=(optional,), target_directives=(optional,))
    assert copied.manifest.items == ()
    assert copied.unresolved_optional_assets == result.unresolved_optional_assets
    assert copied.transaction_evidence.unresolved_optional_directive_ids == ('optional',)
    assert reuse(world, source_result=result, source_result_sha256=canonical_sha256_v4(result), source_directives=(optional,), target_directives=(optional,)) == copied


def test_changed_directive_still_rejects_corrupt_source(world):
    Path(world[0].manifest.items[0].local_path).write_bytes(b'bad')
    directive = world[2][0].model_copy(update={'purpose': 'decorative'})
    with pytest.raises(ValueError): reuse(world, target_directives=(directive,))


def test_crash_retry_completes_copy(world, monkeypatch):
    import src.asset_resolver.v4_reuse as module
    original = module._atomic_write_at
    def fail_copy(fd, parts, data, **kwargs):
        if parts != ('.v4-reuse.json',):
            raise OSError('simulated crash')
        return original(fd, parts, data, **kwargs)
    monkeypatch.setattr(module, '_atomic_write_at', fail_copy)
    with pytest.raises(ValueError): reuse(world)
    monkeypatch.setattr(module, '_atomic_write_at', original)
    assert Path(reuse(world).manifest.items[0].local_path).is_file()


def test_existing_recovery_journal_rejected(world):
    (world[3].asset_root / 'recovery.json').write_text('{}')
    with pytest.raises(ValueError): reuse(world)


def test_search_result_is_reused(world):
    from tests.asset_resolver.test_directive_resolution import SearchProvider, candidate, image_bytes
    _, source, directives, target = world
    directive = directives[0].model_copy(update={'directive_id': 'search-1', 'preferred_source': 'search', 'source': 'search'})
    provider = SearchProvider([candidate(width=1080, height=1440)], raw=image_bytes(1080, 1440))
    result = resolve_v4_asset_directives(directives=(directive,), run_id='run', transaction_id='revision-1', artifact_paths=source, search_provider=provider)
    copied = reuse(world, source_result=result, source_result_sha256=canonical_sha256_v4(result), source_directives=(directive,), target_directives=(directive,))
    assert copied.manifest.items[0].license == 'Pexels License'
    assert copied.manifest.items[0].internal_provenance == result.manifest.items[0].internal_provenance


def test_foreign_target_file_cannot_be_adopted(world):
    (world[3].asset_root / 'foreign.png').write_bytes(b'foreign')
    with pytest.raises(ValueError): reuse(world)


def test_source_kind_must_match_directive_sources(world):
    directive = world[2][0].model_copy(update={'preferred_source': 'search', 'source': 'search'})
    with pytest.raises(ValueError):
        reuse(world, source_directives=(directive,), target_directives=(directive,))


@pytest.mark.parametrize('field,value', [
    ('response_sha256', '0' * 64), ('model', 'other-valid-model'),
])
def test_pinned_result_digest_rejects_valid_provenance_changes(world, field, value):
    from src.schemas.v4.content import canonical_sha256_v4
    result = world[0]
    item = result.manifest.items[0]
    provenance = dict(item.internal_provenance)
    provenance[field] = value
    changed = item.model_copy(update={'internal_provenance': provenance})
    altered = result.model_copy(update={'manifest': result.manifest.model_copy(update={'items': (changed,)})})
    with pytest.raises(ValueError):
        reuse(world, source_result=altered, source_result_sha256=canonical_sha256_v4(result))


def test_complete_source_with_actual_recovery_journal_rejected(world):
    from src.schemas.v4.content import canonical_sha256_v4
    (world[1].asset_root / 'recovery.json').write_text('{}')
    with pytest.raises(ValueError):
        reuse(world, source_result_sha256=canonical_sha256_v4(world[0]))


def test_noncanonical_source_path_rejected_even_with_updated_digest(world):
    from src.schemas.v4.content import canonical_sha256_v4
    result = world[0]
    item = result.manifest.items[0]
    old = Path(item.local_path)
    other = old.parent / 'wrong.webp'
    other.write_bytes(old.read_bytes())
    changed = item.model_copy(update={'local_path': str(other)})
    altered = result.model_copy(update={'manifest': result.manifest.model_copy(update={'items': (changed,)})})
    with pytest.raises(ValueError):
        reuse(world, source_result=altered, source_result_sha256=canonical_sha256_v4(altered))


def test_pinned_search_result_rejects_valid_license_change(world):
    from tests.asset_resolver.test_directive_resolution import SearchProvider, candidate, image_bytes
    _, source, directives, _ = world
    directive = directives[0].model_copy(update={'directive_id': 'search-1', 'preferred_source': 'search', 'source': 'search'})
    provider = SearchProvider([candidate(width=1080, height=1440)], raw=image_bytes(1080, 1440))
    result = resolve_v4_asset_directives(directives=(directive,), run_id='run', transaction_id='revision-1', artifact_paths=source, search_provider=provider)
    item = result.manifest.items[0].model_copy(update={'license': 'another license'})
    altered = result.model_copy(update={'manifest': result.manifest.model_copy(update={'items': (item,)})})
    with pytest.raises(ValueError, match='digest mismatch'):
        reuse(world, source_result=altered, source_result_sha256=canonical_sha256_v4(result), source_directives=(directive,), target_directives=(directive,))


def test_pinned_digest_is_required_and_cannot_be_malformed(world):
    with pytest.raises(ValueError, match='digest mismatch'):
        reuse(world, source_result_sha256='')
    with pytest.raises(ValueError, match='digest mismatch'):
        reuse(world, source_result_sha256='0' * 64)


def test_generated_response_digest_is_distinct_from_normalized_bytes(world):
    item = world[0].manifest.items[0]
    assert item.internal_provenance['response_sha256'] != item.sha256
    assert reuse(world).manifest.items[0].sha256 == item.sha256
